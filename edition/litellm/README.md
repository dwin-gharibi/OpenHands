# edition-litellm: MIT-only LiteLLM Proxy image

The edition's internal LLM gateway is the LiteLLM Proxy, using open-source features only.
The official `ghcr.io/berriai/litellm` image also contains proprietary code (`/app/enterprise`
and the `litellm-enterprise` package, BerriAI Enterprise License). This directory builds our
own image from the MIT `litellm` package on PyPI and removes that code.

## What the image is

- Base `public.ecr.aws/docker/library/python:3.13-slim`; `litellm[proxy]==1.108.3` and `prisma==0.11.0`
  installed under `constraints.txt` (every distribution pinned; each version was published at least
  7 days before 2026-12-02).
- `litellm-enterprise` is installed as a dependency of `litellm[proxy]` and then uninstalled. The proxy
  starts and serves every feature the edition uses without it. There is no `/app/enterprise`.
- The packaged admin UI is deleted (`/ui` returns 404), `DISABLE_ADMIN_UI=True` is also set.
- Prisma client and engines are generated and downloaded at build time; the proxy runs
  `prisma migrate deploy` itself at startup. At runtime the only network need is Postgres: it starts,
  migrates and serves on a Docker `--internal` network.
- Runs as non-root uid 10001. Starts `litellm --config /app/config.yaml --port 4000`.

Environment (required): `DATABASE_URL`, `LITELLM_MASTER_KEY`, `LITELLM_SALT_KEY` (never change it after
first start, it encrypts stored provider keys). Set in the image: `STORE_MODEL_IN_DB=True`,
`LITELLM_LOCAL_MODEL_COST_MAP=True`, `LITELLM_TELEMETRY_DISABLED=true`, `DISABLE_ADMIN_UI=True`,
`PRISMA_OFFLINE_MODE=true` and the `LITELLM_LOCAL_*` switches that stop remote fetches.

`config.yaml` restricts personal and team key generation to `proxy_admin` (under `litellm_settings`).
Models are not in the file: they live in the database and are managed over the admin API. Workspace keys
should also use `key_type="llm_api"` (llm routes only). Without both, a default team key can mint a
personal key with no budget (verified by the test against a bare config).

## Build and test

```
# Behind a TLS-intercepting proxy, pass its CA as a build secret:
docker build -t edition-litellm:1.108.3 --secret id=build_ca,src=/path/to/ca.pem edition/litellm
cd edition/gateway && EDITION_BUILD_CA_BUNDLE=/path/to/ca.pem uv run pytest -q -m docker ../litellm/tests
```

The test builds the image if the tag is missing or its Dockerfile/constraints/config hash differs,
runs Postgres, a fake OpenAI upstream (this image plus `tests/fake_openai.py`) and the proxy on one
`--internal` network, and removes everything it created (label `edition.test=litellm-image`).

## Regenerate `constraints.txt`

```
uv pip compile requirements.in --python-version 3.13 --python-platform x86_64-manylinux_2_28 \
  --exclude-newer <date at least 7 days ago> --no-header --no-annotate -o constraints.txt
```

`constraints.txt` also pins `litellm-enterprise`; it is installed and then removed. Check the upload
time of any version you add on PyPI before committing it. The Prisma CLI (npm `prisma`) is fetched
by `prisma-client-py` at build time and is not covered by `constraints.txt`.

## Licenses of installed distributions

Audited with `importlib.metadata` inside the image (`tests/license_audit.py`, asserted by
`test_every_distribution_has_an_osi_license`). 118 distributions, all OSI-approved licenses, with one
documented exception: `numpy` (BSD-3-Clause) bundles some CC0-1.0 files. `psycopg` is LGPL-3.0 (OSI
approved; used as a separate library, not modified).

| License (as declared) | Count | Distributions |
|---|---|---|
| MIT | 48 | annotated-doc 0.0.7, annotated-types 0.8.0, anyio 4.16.0, APScheduler 3.11.3, attrs 26.1.0, azure-core 1.41.0, azure-identity 1.27.0, backoff 2.2.1, charset-normalizer 3.5.3, croniter 7.0.0, Expression 5.8.0, fastapi 0.165.0, fastapi-sso 0.23.0, filelock 4.3.1, gunicorn 23.0.0, h11 0.16.0, h2 4.4.1, hiredis 3.5.0, hpack 4.2.0, inquirerpy 0.3.4, jiter 0.19.0, jmespath 1.1.0, jsonschema 4.26.0, jsonschema-specifications 2025.9.1, litellm 1.108.3, litellm-proxy-extras 0.4.110, mcp 2.3.0, mcp-types 2.3.0, msal 1.39.0, pfzy 0.3.4, pip 26.2.2, polars-runtime-32 1.44.2, pydantic 2.14.4, pydantic-settings 2.16.3, pydantic_core 2.50.5, PyJWT 2.15.1, PyYAML 6.0.4, redis 8.2.0, referencing 0.37.0, rich 13.9.4, rpds-py 2026.9.1, six 1.17.0, tomlkit 0.15.3, truststore 0.10.5, typing-inspection 0.4.5, tzlocal 5.4.5, urllib3 2.8.0, zipp 4.1.2 |
| BSD-3-Clause | 16 | click 8.5.1, fsspec 2026.9.0, granian 2.8.9, httpcore 1.0.9, httpcore2 2.16.2, httpx 0.28.1, httpx2 2.16.2, idna 3.20, MarkupSafe 3.0.4, oauthlib 4.0.1, pycparser 3.12, python-dotenv 1.2.4, sse-starlette 3.7.1, starlette 1.10.0, uvicorn 0.54.0, websockets 15.0.1 |
| Apache-2.0 | 14 | boto3 1.44.11, botocore 1.44.11, frozenlist 1.8.0, hf-xet 1.8.0, huggingface_hub 1.33.0, importlib_metadata 8.9.0, multidict 7.2.1, openai 3.59.0, opentelemetry-api 1.45.2, propcache 0.5.4, PyNaCl 1.6.2, python-multipart 0.0.34, requests 2.34.2, yarl 1.25.1 |
| MIT License | 8 | azure-storage-blob 12.31.1, hyperframe 6.1.0, markdown-it-py 4.3.0, mdurl 0.1.2, msal-extensions 1.3.1, polars 1.44.2, uvloop 0.23.0, wcwidth 0.9.5 |
| BSD License | 4 | fastuuid 0.14.0, isodate 0.7.2, Jinja2 3.1.6, prompt_toolkit 3.0.53 |
| PSF-2.0 | 2 | aiohappyeyeballs 2.7.1, typing_extensions 4.16.0 |
| Apache 2.0 | 2 | aiosignal 1.4.0, pyroscope-io 0.8.16 |
| LGPL-3.0-only | 2 | psycopg 3.3.9, psycopg-binary 3.3.9 |
| BSD-2-Clause | 2 | Pygments 2.21.0, rq 2.12.0 |
| Apache-2.0 AND MIT | 1 | aiohttp 3.14.5 |
| MPL-2.0 | 1 | certifi 2026.11.20 |
| MIT-0 | 1 | cffi 2.1.1 |
| Apache-2.0 OR BSD-3-Clause | 1 | cryptography 50.0.2 |
| ISC | 1 | dnspython 2.9.2 |
| Unlicense | 1 | email-validator 2.4.0 |
| BSD | 1 | nodeenv 1.12.0 |
| BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | 1 | numpy 2.5.5 |
| MPL-2.0 AND (Apache-2.0 OR MIT) | 1 | orjson 3.13.0 |
| Apache-2.0 OR BSD-2-Clause | 1 | packaging 26.4 |
| APACHE | 1 | prisma 0.11.0 |
| Dual License | 1 | python-dateutil 2.9.0.post0 |
| Apache-2.0 AND CNRI-Python | 1 | regex 2026.11.23 |
| ZPL-2.1 | 1 | RestrictedPython 8.5 |
| Apache License 2.0 | 1 | s3transfer 0.19.3 |
| MIT OR Apache-2.0 | 1 | sniffio 1.3.1 |
| BSD 3-Clause License | 1 | soundfile 0.14.0 |
| MIT License  Copyright (c) 202 | 1 | tiktoken 0.14.0 |
| Apache Software License | 1 | tokenizers 0.23.3 |
| MPL-2.0 AND MIT | 1 | tqdm 4.70.1 |
