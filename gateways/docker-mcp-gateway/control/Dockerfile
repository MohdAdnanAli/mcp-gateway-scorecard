# The positive control's enforcement point. python:3.12-slim, like the fixture
# and the test IdP: the interceptor is standard library only, so the build needs
# the base image and nothing from PyPI.
FROM python:3.12-slim

WORKDIR /app
COPY interceptor.py /app/interceptor.py

# The deny list is configuration, not code: compose sets it, and the value is
# recorded by /health so a run can say which list was in force.
ENV PYTHONUNBUFFERED=1 \
    CONTROL_PORT=8899 \
    CONTROL_DENY_TOOLS=add

EXPOSE 8899

CMD ["python3", "/app/interceptor.py"]
