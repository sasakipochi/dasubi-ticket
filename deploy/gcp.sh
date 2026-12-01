#!/usr/bin/env bash
# Google Cloud (プロジェクト dasubi-ticket、東京) へのデプロイ。
#   deploy/gcp.sh push                 イメージを build して Artifact Registry へ
#   deploy/gcp.sh deploy staging|prod  Cloud Run サービスを更新 (直前に push したイメージ)
#   deploy/gcp.sh migrate staging|prod マイグレーション (ジョブを作成・更新して1回実行)
#   deploy/gcp.sh jobs prod            メール再送ジョブと Cloud Scheduler (5分ごと) を作成・更新
#   deploy/gcp.sh manage staging|prod <manage.py の引数...>   管理コマンドを1回だけ実行
# 環境ごとの値は deploy/gcp.env (git 管理外) に書く。例は deploy/gcp.env.example
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f deploy/gcp.env ] && . deploy/gcp.env

PROJECT=${GCP_PROJECT:?deploy/gcp.env に GCP_PROJECT を書く}
REGION=${GCP_REGION:-asia-northeast1}
PROJECT_NUMBER=${GCP_PROJECT_NUMBER:?deploy/gcp.env に GCP_PROJECT_NUMBER を書く}
REPO=$REGION-docker.pkg.dev/$PROJECT/${GCP_AR_REPO:-dasubi-ticket}
SQL=$PROJECT:$REGION:${GCP_SQL_INSTANCE:-dasubi-db}
RUN_SA=ticket-run@$PROJECT.iam.gserviceaccount.com
SCHED_SA=ticket-scheduler@$PROJECT.iam.gserviceaccount.com
AWS_ROLE_ARN=${AWS_ROLE_ARN:?deploy/gcp.env に AWS_ROLE_ARN (SES 送信用ロール) を書く}
TAG_FILE=deploy/.last-image

env_of() {  # 環境ごとの設定
  case "$1" in
    staging)
      SERVICE=ticket-staging; SUFFIX=-staging
      SITE_URL=https://ticket-staging-$PROJECT_NUMBER.$REGION.run.app
      MAX=1; MIN=0
      EXTRA_ENV="EMAIL_ALLOWED_RECIPIENTS=${STAGING_ALLOWED_RECIPIENTS:?deploy/gcp.env に STAGING_ALLOWED_RECIPIENTS を書く}"
      ;;
    prod)
      SERVICE=ticket-web; SUFFIX=
      SITE_URL=${PROD_SITE_URL:-https://ticket-web-$PROJECT_NUMBER.$REGION.run.app}
      MAX=3; MIN=${PROD_MIN_INSTANCES:-0}
      EXTRA_ENV="SECURE_HSTS_SECONDS=${PROD_HSTS_SECONDS:-0},ADMIN_REQUIRE_OTP=${PROD_ADMIN_REQUIRE_OTP:-true}"
      ;;
    *) echo "staging か prod を指定" >&2; exit 1 ;;
  esac
  HOST=${SITE_URL#https://}
  ENV_VARS="SITE_URL=$SITE_URL,DJANGO_ALLOWED_HOSTS=$HOST,EMAIL_MODE=ses,AWS_REGION=ap-northeast-1,AWS_ROLE_ARN=$AWS_ROLE_ARN,SES_CONFIGURATION_SET=dasubi-ticket,CONTACT_EMAIL=info@dasubi.org,REPLY_TO_EMAIL=info@dasubi.org,TRUSTED_PROXY_COUNT=1,WEB_WORKERS=1,WEB_THREADS=6,DB_CONN_MAX_AGE=60,$EXTRA_ENV"
  SECRETS="DJANGO_SECRET_KEY=django-secret-key$SUFFIX:latest,DATABASE_URL=database-url$SUFFIX:latest,ANYMAIL_WEBHOOK_SECRET=anymail-webhook-secret:latest"
  # 一般販売 (Stripe): Secret Manager にキーがあれば有効
  if gcloud secrets describe stripe-secret-key --project $PROJECT >/dev/null 2>&1; then
    SECRETS="$SECRETS,STRIPE_SECRET_KEY=stripe-secret-key:latest,STRIPE_WEBHOOK_SECRET=stripe-webhook-secret:latest"
    ENV_VARS="$ENV_VARS,STRIPE_LIVEMODE=${STRIPE_LIVEMODE:-false}"
  fi
  # Google ログイン: クライアント ID は gcp.env、シークレットは Secret Manager (どちらかがなければ無効)
  if [ -n "${GOOGLE_CLIENT_ID:-}" ] && gcloud secrets describe google-oauth-client-secret --project $PROJECT >/dev/null 2>&1; then
    ENV_VARS="$ENV_VARS,GOOGLE_CLIENT_ID=$GOOGLE_CLIENT_ID"
    SECRETS="$SECRETS,GOOGLE_CLIENT_SECRET=google-oauth-client-secret:latest"
  fi
}

image() { cat "$TAG_FILE"; }

cmd=${1:-}; shift || true
case "$cmd" in
  push)
    tag=$(date +%Y%m%d-%H%M%S)
    docker build -t "$REPO/web:$tag" .
    docker push "$REPO/web:$tag"
    echo "$REPO/web:$tag" > "$TAG_FILE"
    echo "pushed $(image)"
    ;;
  deploy)
    env_of "$1"
    gcloud run deploy "$SERVICE" --project $PROJECT --region $REGION --image "$(image)" \
      --service-account $RUN_SA --add-cloudsql-instances $SQL \
      --set-env-vars "$ENV_VARS" --set-secrets "$SECRETS" \
      --cpu 1 --memory 512Mi --concurrency 20 --timeout 30 \
      --min-instances $MIN --max-instances $MAX \
      --allow-unauthenticated --ingress all --labels project=dasubi-ticket
    ;;
  migrate|manage)
    env_of "$1"; shift
    job=$SERVICE-$cmd
    if [ "$cmd" = migrate ]; then args="migrate,--noinput"; else args=$(IFS=,; echo "$*"); fi
    gcloud run jobs deploy "$job" --project $PROJECT --region $REGION --image "$(image)" \
      --service-account $RUN_SA --set-cloudsql-instances $SQL \
      --set-env-vars "$ENV_VARS" --set-secrets "$SECRETS" \
      --command python --args "manage.py,$args" --max-retries 0 --task-timeout 600 --labels project=dasubi-ticket
    gcloud run jobs execute "$job" --project $PROJECT --region $REGION --wait
    ;;
  jobs)
    env_of "$1"
    job=$SERVICE-send-outbox
    gcloud run jobs deploy "$job" --project $PROJECT --region $REGION --image "$(image)" \
      --service-account $RUN_SA --set-cloudsql-instances $SQL \
      --set-env-vars "$ENV_VARS" --set-secrets "$SECRETS" \
      --command python --args "manage.py,send_outbox" --max-retries 0 --task-timeout 240 --labels project=dasubi-ticket
    gcloud run jobs add-iam-policy-binding "$job" --project $PROJECT --region $REGION \
      --member "serviceAccount:$SCHED_SA" --role roles/run.invoker >/dev/null
    uri="https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/$job:run"
    if gcloud scheduler jobs describe "$job-5min" --project $PROJECT --location $REGION >/dev/null 2>&1; then op=update; else op=create; fi
    gcloud scheduler jobs $op http "$job-5min" --project $PROJECT --location $REGION \
      --schedule "*/5 * * * *" --time-zone Asia/Tokyo --uri "$uri" --http-method POST \
      --oauth-service-account-email $SCHED_SA
    ;;
  *) sed -n '2,10p' "$0"; exit 1 ;;
esac
