FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY requirements.txt .
# libatomic1: Playwright'ın Node çalıştırıcısı ister, slim imajda yok
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*
COPY ilan_cek.py arsiv_cek.py akademisyen.py analiz.py parse_kadro.py veritabani.py server.py index.html ./
RUN mkdir /data && chown 1000:1000 /data
ENV HOME=/tmp ILAN_DB=/data/ilanlar.db ILAN_HOST=0.0.0.0 ILAN_PORT=8000
USER 1000:1000
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"ILAN_PORT\"]}/saglik',timeout=4)"
CMD ["python", "server.py"]
