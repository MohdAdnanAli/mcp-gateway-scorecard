# The scorecard test IdP. No build dependencies: python:3.12-slim already has
# everything idp_jwt.py and server.py import, so `docker compose build test-idp`
# needs the base image and nothing from PyPI. The signing key is not baked in;
# it arrives as TEST_IDP_SIGNING_KEY from .env at run time.
FROM python:3.12-slim

WORKDIR /app
COPY idp_jwt.py mint.py server.py /app/

ENV PYTHONUNBUFFERED=1 \
    TEST_IDP_PORT=8088

EXPOSE 8088

CMD ["python3", "/app/server.py"]
