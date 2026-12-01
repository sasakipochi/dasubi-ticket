# ダスビダーニャ チケット (k3s と Cloud Run で同じイメージを使う)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PORT=8080
WORKDIR /app
COPY requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && useradd -r -u 10001 app
COPY app/ /app/
COPY data/seats-geigeki-concert.csv /app/data/seats-geigeki-concert.csv
# 静的ファイルはビルド時に集める
RUN DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput
USER app
EXPOSE 8080
# アクセスログは出さない (URL を残さないため。エラーは標準エラーに出る)
CMD exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT} --workers ${WEB_WORKERS:-2} --threads ${WEB_THREADS:-4} --timeout 30 --graceful-timeout 20
