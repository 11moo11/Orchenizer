FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY orchenizer ./orchenizer
COPY config/genres.yml ./defaults/genres.yml
ENV MUSIC_DIR=/music CONFIG_DIR=/config PORT=8080
VOLUME ["/music", "/config"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:%s/health'%os.environ.get('PORT','8080'))"
CMD ["python", "-m", "orchenizer"]
