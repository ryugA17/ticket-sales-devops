FROM ghcr.io/astral-sh/uv:0.14.0-python3.14-trixie-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.14-slim-trixie
# The service never installs packages, and pip bundles an old setuptools with a known flaw.
RUN pip uninstall --yes --root-user-action=ignore pip \
    && useradd --uid 10001 --no-create-home tickets
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 10001
EXPOSE 8000
ENTRYPOINT ["tickets"]
CMD ["api"]
