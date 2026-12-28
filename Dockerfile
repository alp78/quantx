# syntax=docker/dockerfile:1
#
# QuantX in a container: the same wheel a release ships, on the versions the
# test suite ran against.
#
#   docker run --rm -p 127.0.0.1:8000:8000 ghcr.io/alp78/quantx        # the demo
#   docker compose up web                                              # your own state
#
# Publish the port on 127.0.0.1, as above. The dashboard has no login because
# it is meant to be unreachable from anywhere but the machine it runs on; inside
# a container it has to listen on 0.0.0.0, so the `-p 127.0.0.1:` on the host
# side is what keeps that true.

# -- 1. the dashboard, compiled once and thrown away ---------------------------
FROM node:22-bookworm-slim AS dashboard
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# -- 2. the wheel, and an environment to put it in ------------------------------
FROM python:3.13-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
WORKDIR /src
COPY pyproject.toml hatch_build.py README.md LICENSE NOTICE .env.example requirements.lock ./
COPY src/ src/
COPY --from=dashboard /src/frontend/build frontend/build
RUN uv build --wheel --out-dir /dist
# `-c requirements.lock`: only what the package needs is installed, but each of
# those at exactly the version the lockfile pins. The lockfile also describes a
# research environment several times this size; none of that comes along.
RUN uv venv /opt/quantx \
 && uv pip install --python /opt/quantx/bin/python --no-cache -c requirements.lock /dist/*.whl

# -- 3. what ships --------------------------------------------------------------
FROM python:3.13-slim-bookworm
LABEL org.opencontainers.image.title="QuantX" \
      org.opencontainers.image.description="A small automated trend-following system, with a dashboard that shows its reasoning" \
      org.opencontainers.image.source="https://github.com/alp78/quantx" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=build /opt/quantx /opt/quantx
ENV PATH="/opt/quantx/bin:$PATH" \
    PYTHONUNBUFFERED=1
# Not root: the process reads broker keys and writes an order journal, and has
# no business being able to do anything else to the machine.
RUN useradd --create-home --uid 10001 quantx
USER quantx
# One system, one folder: mount yours here for .env, data/ and state/.
WORKDIR /quantx
EXPOSE 8000
ENTRYPOINT ["quantx"]
CMD ["demo", "--host", "0.0.0.0"]
