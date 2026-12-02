def pytest_configure(config):
    config.addinivalue_line("markers", "docker: tests that need a Docker daemon")
