FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY web/requirements.txt /srv/web/requirements.txt
RUN pip install --no-cache-dir -r /srv/web/requirements.txt && useradd -m -u 1000 app
COPY agent.py /srv/agent.py
COPY web /srv/web
RUN mkdir -p /srv/web/data && chown -R app:app /srv/web/data
USER app
WORKDIR /srv/web
EXPOSE 8000
# One process with threads: the background worker runs inside it.
CMD ["gunicorn", "-w", "1", "--threads", "8", "-b", "0.0.0.0:8000", "--timeout", "120", "--access-logfile", "-", "app:app"]
