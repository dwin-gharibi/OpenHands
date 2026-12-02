"""Docker tests for the MIT-only LiteLLM Proxy image (edition/litellm).

Run with the gateway venv (the gateway's default run does not collect this directory):
    cd edition/gateway && uv run pytest -q -m docker ../litellm/tests

Everything created here carries the label edition.test=litellm-image and is removed by a
finalizer. The proxy and the fake upstream run on a Docker --internal network (no internet)
next to Postgres.
"""

import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.docker

HERE = Path(__file__).resolve().parent
CONTEXT = HERE.parent
IMAGE = "edition-litellm:1.108.3"
LABEL = "edition.test=litellm-image"
POSTGRES = "postgres:16"
MASTER = "sk-master-test"
SALT = "sk-salt-test-0123456789"
UPSTREAM_KEY = "sk-upstream-secret"
PASSWORD = "pw"


def docker(*args, check=True, timeout=120, input=None):
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, input=input
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result


def _build_hash():
    h = hashlib.sha256()
    for name in ("Dockerfile", "constraints.txt", "config.yaml"):
        h.update((CONTEXT / name).read_bytes())
    return h.hexdigest()[:16]


def _sweep():
    for kind, listing in (
        ("container", ["ps", "-aq"]),
        ("network", ["network", "ls", "-q"]),
        ("volume", ["volume", "ls", "-q"]),
    ):
        ids = docker(*listing, "--filter", f"label={LABEL}", check=False).stdout.split()
        if ids:
            cmd = {"container": ["rm", "-f", "-v"], "network": ["network", "rm"], "volume": ["volume", "rm"]}[kind]
            docker(*cmd, *ids, check=False)


@pytest.fixture(scope="session", autouse=True)
def _cleanup():
    yield
    _sweep()


@pytest.fixture(scope="session")
def image():
    want = _build_hash()
    have = docker(
        "image", "inspect", "-f", '{{index .Config.Labels "edition.build-hash"}}', IMAGE, check=False
    ).stdout.strip()
    if have != want:
        # Optional: EDITION_BUILD_CA_BUNDLE=<pem> for builds behind a TLS-intercepting proxy.
        ca = os.environ.get("EDITION_BUILD_CA_BUNDLE")
        secret = ["--secret", f"id=build_ca,src={ca}"] if ca else []
        docker("build", "-t", IMAGE, "--label", f"edition.build-hash={want}", *secret, str(CONTEXT), timeout=1800)
    return IMAGE


def run_in_image(image, *args, entrypoint="python", mounts=()):
    mount_args = [x for m in mounts for x in ("-v", m)]
    return docker("run", "--rm", "--label", LABEL, *mount_args, "--entrypoint", entrypoint, image, *args)


# ---------------------------------------------------------------- image contents


def test_image_has_no_enterprise_code(image):
    script = (
        "import importlib.util, importlib.metadata as m, os, json;"
        "print(json.dumps({'spec': importlib.util.find_spec('litellm_enterprise') is not None,"
        " 'app_enterprise': os.path.exists('/app/enterprise'),"
        " 'dists': sorted(d.metadata['Name'].lower() for d in m.distributions())}))"
    )
    info = json.loads(run_in_image(image, "-I", "-c", script).stdout)
    assert info["spec"] is False
    assert info["app_enterprise"] is False
    assert "litellm-enterprise" not in info["dists"]
    assert "litellm" in info["dists"]
    found = run_in_image(
        image, "-c",
        "find / -xdev \\( -iname 'litellm_enterprise*' -o -iname 'litellm-enterprise*' -o -path /app/enterprise \\) "
        "-not -path '/proc/*' 2>/dev/null | head",
        entrypoint="sh",
    ).stdout.strip()
    assert found == ""


def test_image_is_hardened(image):
    cfg = json.loads(docker("image", "inspect", image).stdout)[0]["Config"]
    env = dict(e.split("=", 1) for e in cfg["Env"])
    assert env["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
    assert env["LITELLM_TELEMETRY_DISABLED"] == "true"
    assert env["STORE_MODEL_IN_DB"] == "True"
    assert env["DISABLE_ADMIN_UI"] == "True"
    assert cfg["User"] not in ("", "0", "root")
    uid = run_in_image(image, "-c", "id -u", entrypoint="sh").stdout.strip()
    assert uid != "0"


def test_every_distribution_has_an_osi_license(image):
    rows = json.loads(
        run_in_image(image, "-I", "/audit/license_audit.py", mounts=[f"{HERE}:/audit:ro"]).stdout
    )
    assert len(rows) > 50
    assert not [r for r in rows if r["name"].lower() == "litellm-enterprise"]
    unresolved = [r for r in rows if not _osi_license(r)]
    assert unresolved == [], unresolved


OSI_SPDX = {
    "MIT", "MIT-CMU", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "PSF-2.0", "MPL-2.0",
    "Python-2.0", "Unlicense", "LGPL-3.0-or-later", "LGPL-2.1-or-later", "0BSD", "BlueOak-1.0.0",
    "HPND", "Zlib", "Python-2.0.1", "LGPL-3.0-only", "LGPL-2.1-only", "MIT-0", "ZPL-2.1", "CNRI-Python",
}
# SPDX parts that are not OSI-approved but are accepted, with the reason.
ACCEPTED_EXCEPTIONS = {
    # numpy is BSD-3-Clause; its wheel also bundles a few CC0-1.0 (public-domain dedicated) files.
    "numpy": {"CC0-1.0"},
}
OSI_WORDS = ("mit", "bsd", "apache", "isc", "mozilla", "mpl", "psf", "python software", "lgpl", "unlicense",
             "hpnd", "zlib", "lesser general public", "public domain", "blue oak")


def _osi_license(row):
    if row["license_expression"]:
        parts = [p.strip("() ") for p in row["license_expression"].replace(" AND ", " OR ").split(" OR ")]
        allowed = OSI_SPDX | ACCEPTED_EXCEPTIONS.get(row["name"].lower(), set())
        return all(p.split(" WITH ")[0] in allowed for p in parts)
    if any("OSI Approved" in c for c in row["classifiers"]):
        return True
    text = row["license"].lower()
    return bool(text) and any(w in text for w in OSI_WORDS)


# ---------------------------------------------------------------- running stack


class Stack:
    def __init__(self):
        self.suffix = uuid.uuid4().hex[:8]
        self.net = f"edition-litellm-test-{self.suffix}"
        self.client = None
        self.base = None
        self.fake_base = None
        self.startup_seconds = None
        self.container = None

    def ip(self, name):
        fmt = '{{(index .NetworkSettings.Networks "%s").IPAddress}}' % self.net
        return docker("inspect", "-f", fmt, name).stdout.strip()

    def run(self, name, *args):
        docker("run", "-d", "--label", LABEL, "--network", self.net, "--name", name, *args)

    def start_litellm(self, image, name, extra=()):
        t0 = time.monotonic()
        self.run(
            name, "--network-alias", name,
            "-e", f"DATABASE_URL=postgresql://postgres:{PASSWORD}@pg:5432/litellm",
            "-e", f"LITELLM_MASTER_KEY={MASTER}", "-e", f"LITELLM_SALT_KEY={SALT}",
            *extra, image,
        )
        base = f"http://{self.ip(name)}:4000"
        deadline = t0 + 120
        while time.monotonic() < deadline:
            try:
                r = httpx.get(f"{base}/health/readiness", timeout=3)
                if r.status_code == 200 and r.json().get("db") == "connected":
                    return base, time.monotonic() - t0
            except httpx.HTTPError:
                pass
            if docker("inspect", "-f", "{{.State.Running}}", name).stdout.strip() != "true":
                break
            time.sleep(1)
        raise RuntimeError("litellm did not become ready:\n" + docker("logs", name, check=False).stdout[-4000:])


@pytest.fixture(scope="module")
def stack(image, tmp_path_factory):
    s = Stack()
    docker("network", "create", "--internal", "--label", LABEL, s.net)
    s.run("pg", "--network-alias", "pg", "--tmpfs", "/var/lib/postgresql/data",
          "-e", f"POSTGRES_PASSWORD={PASSWORD}", "-e", "POSTGRES_DB=litellm", POSTGRES)
    for _ in range(60):
        if docker("exec", "pg", "pg_isready", "-U", "postgres", "-d", "litellm", check=False).returncode == 0:
            break
        time.sleep(1)
    time.sleep(2)
    # Fake OpenAI upstream: the built image (has python) + the mounted recorder script.
    s.run("fake-upstream", "--network-alias", "fake-upstream", "-v", f"{HERE}/fake_openai.py:/fake/fake_openai.py:ro",
          "--entrypoint", "python", image, "-I", "/fake/fake_openai.py")
    s.fake_base = f"http://{s.ip('fake-upstream')}:8080"
    for _ in range(30):
        try:
            httpx.get(f"{s.fake_base}/_requests", timeout=2)
            break
        except httpx.HTTPError:
            time.sleep(0.5)
    s.base, s.startup_seconds = s.start_litellm(image, "litellm")
    s.client = httpx.Client(base_url=s.base, timeout=60, headers={"Authorization": f"Bearer {MASTER}"})
    s.tmp = tmp_path_factory.mktemp("litellm")
    yield s
    s.client.close()
    _sweep()


def _ok(r):
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    return r.json()


@pytest.fixture(scope="module")
def model(stack):
    _ok(stack.client.post("/model/new", json={
        "model_name": "fake-gpt",
        "litellm_params": {
            "model": "openai/fake-gpt", "api_base": "http://fake-upstream:8080/v1", "api_key": UPSTREAM_KEY,
            "input_cost_per_token": 0.001, "output_cost_per_token": 0.001,
        },
    }))
    return "fake-gpt"


def ensure_user(client, user_id):
    r = client.post("/user/new", json={"user_id": user_id, "user_role": "internal_user"})
    assert r.status_code == 200 or "already exists" in r.text or "duplicate" in r.text.lower(), r.text


def make_key(stack, team_id, key_type="llm_api", user_id="u1", max_budget=None):
    ensure_user(stack.client, user_id)
    _ok(stack.client.post("/team/new", json={"team_id": team_id, "models": ["fake-gpt"], **({"max_budget": max_budget} if max_budget else {})}))
    body = {"team_id": team_id, "user_id": user_id, "models": ["fake-gpt"]}
    if key_type:
        body["key_type"] = key_type
    return _ok(stack.client.post("/key/generate", json=body))["key"]


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


def chat(stack, key, **extra):
    body = {"model": "fake-gpt", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10, **extra}
    return httpx.post(f"{stack.base}/v1/chat/completions", json=body, headers=bearer(key), timeout=60)


def fake_requests(stack):
    return httpx.get(f"{stack.fake_base}/_requests", timeout=10).json()


def test_starts_and_migrates_offline_within_60s(stack):
    assert stack.startup_seconds < 60
    ready = httpx.get(f"{stack.base}/health/readiness", timeout=5).json()
    assert ready["db"] == "connected"
    # No internet from the proxy container: the network is --internal.
    probe = docker(
        "exec", "litellm", "python", "-I", "-c",
        "import socket; s=socket.socket(); s.settimeout(3); s.connect(('1.1.1.1',443))",
        check=False,
    )
    assert probe.returncode != 0
    # Admin UI is not served at all.
    assert httpx.get(f"{stack.base}/ui/", timeout=5, follow_redirects=True).status_code == 404


def test_llm_api_key_cannot_call_management_routes(stack, model):
    key = make_key(stack, "mgmt-team")
    h = bearer(key)
    calls = [
        ("POST", "/key/generate", {}),
        ("POST", "/key/update", {"key": key, "max_budget": 1000}),
        ("POST", "/user/new", {"user_email": "x@example.com"}),
        ("POST", "/team/new", {"team_id": "evil"}),
        ("POST", "/model/new", {"model_name": "m", "litellm_params": {"model": "openai/x"}}),
        ("GET", "/spend/logs", None),
    ]
    for method, path, body in calls:
        r = httpx.request(method, f"{stack.base}{path}", json=body, headers=h, timeout=30)
        assert r.status_code in (401, 403), f"{method} {path} -> {r.status_code} {r.text}"


def test_default_team_key_self_minting_is_closed(stack, model, image):
    # Control: bare config (no key_generation_settings). A default team key mints a personal key.
    (stack.tmp / "bare.yaml").write_text("general_settings: {}\n")
    base, _ = stack.start_litellm(
        image, "litellm-control", extra=["-v", f"{stack.tmp / 'bare.yaml'}:/app/config.yaml:ro"]
    )
    try:
        mk = httpx.Client(base_url=base, timeout=60, headers=bearer(MASTER))
        ensure_user(mk, "uc")
        _ok(mk.post("/team/new", json={"team_id": "ctl", "models": ["fake-gpt"]}))
        default_key = _ok(mk.post("/key/generate", json={"team_id": "ctl", "user_id": "uc"}))["key"]
        r = httpx.post(f"{base}/key/generate", json={}, headers=bearer(default_key), timeout=30)
        assert r.status_code == 200 and r.json()["key"].startswith("sk-"), (r.status_code, r.text)
        assert r.json().get("team_id") is None
    finally:
        docker("rm", "-f", "litellm-control", check=False)
    # Our config closes it for a default key; llm_api keys are refused by route.
    default_key = make_key(stack, "mint-default", key_type=None, user_id="u-default")
    r = httpx.post(f"{stack.base}/key/generate", json={}, headers=bearer(default_key), timeout=30)
    print(f"\nSELF_MINT default key on edition config: {r.status_code} {r.text}")
    assert r.status_code == 400 and "restricted by admin" in r.text, (r.status_code, r.text)
    llm_key = make_key(stack, "mint-llm", key_type="llm_api", user_id="u-llm")
    r = httpx.post(f"{stack.base}/key/generate", json={}, headers=bearer(llm_key), timeout=30)
    print(f"SELF_MINT llm_api key on edition config: {r.status_code} {r.text}")
    assert r.status_code in (401, 403), (r.status_code, r.text)


def test_chat_and_stream_reach_fake_upstream_with_org_key(stack, model):
    key = make_key(stack, "org-1")
    before = len(fake_requests(stack))
    r = chat(stack, key)
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "Hello"

    with httpx.stream(
        "POST", f"{stack.base}/v1/chat/completions", headers=bearer(key), timeout=60,
        json={"model": "fake-gpt", "stream": True, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10},
    ) as resp:
        assert resp.status_code == 200
        lines = [ln for ln in resp.iter_lines() if ln.startswith("data: ")]
    assert lines[-1] == "data: [DONE]"
    text = "".join(
        c["choices"][0]["delta"].get("content") or ""
        for c in (json.loads(ln[6:]) for ln in lines[:-1]) if c.get("choices")
    )
    assert text == "Hello"

    seen = fake_requests(stack)[before:]
    assert [s["path"] for s in seen] == ["/v1/chat/completions"] * 2
    # The stored upstream key is used; the workspace key never reaches the upstream.
    for s in seen:
        assert s["headers"]["authorization"] == f"Bearer {UPSTREAM_KEY}"
    assert seen[1]["body"]["stream"] is True


def test_client_api_base_rejected(stack, model):
    key = make_key(stack, "org-apibase")
    before = len(fake_requests(stack))
    r = chat(stack, key, api_base="http://fake-upstream:8080/v1")
    assert r.status_code == 401, (r.status_code, r.text)
    assert "api_base" in r.text
    assert len(fake_requests(stack)) == before


def test_budget_exceeded_shape(stack, model):
    key = make_key(stack, "budget-team", max_budget=0.15)
    first = chat(stack, key)
    assert first.status_code == 200, first.text  # one call costs 0.2, the cap is crossed
    second = None
    for _ in range(30):  # spend counters update after the response
        second = chat(stack, key)
        if second.status_code != 200:
            break
        time.sleep(1)
    recorded = {"status": second.status_code, "body": second.json()}
    print("\nBUDGET_EXCEEDED_RECORDED " + json.dumps(recorded))
    assert second.status_code == 422
    assert second.json()["error"]["type"] == "budget_exceeded"
    assert "Budget has been exceeded" in second.json()["error"]["message"]
