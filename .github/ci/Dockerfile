# Test image for the runtime suite. Built with runtime/ as the context; tests run from it without a network.
FROM python:3.13.14-slim-bookworm@sha256:67a1e1f215ccda113cfc024e8639049257e88f273898f595b61476d128d387e8

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl fonts-noto-cjk libatomic1 openssl \
    && curl -sSfL -o /tmp/age.tar.gz https://github.com/FiloSottile/age/releases/download/v1.4.0/age-v1.4.0-linux-amd64.tar.gz \
    && echo "63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd  /tmp/age.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/age.tar.gz -C /usr/local/bin --strip-components=1 age/age age/age-keygen \
    && rm -rf /tmp/age.tar.gz /var/lib/apt/lists/*

COPY requirements-linux.lock /tmp/requirements-linux.lock
RUN python -m pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements-linux.lock \
    && python -m playwright install --with-deps chromium webkit \
    && useradd --create-home --uid 10001 ci

USER ci
