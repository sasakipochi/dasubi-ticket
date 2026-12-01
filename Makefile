# ダスビダーニャ チケット: 手元の k3s へのビルド・デプロイ
#   make            … テスト → イメージを build/push → k3s に適用 → マイグレーション → 再起動
#   make seed       … 公演・座席 (公式座席表から作った CSV)・テスト用クーポンを登録
#   make test       … 自動テスト (手元の PostgreSQL コンテナ dasubi-pg を使う)
#   make status / logs / down
REGISTRY  ?= localhost:5000
IMAGE     := $(REGISTRY)/dasubi-ticket:dev
NS        := dasubi-ticket
export KUBECONFIG ?= $(HOME)/.kube/config
PY        := .venv/bin/python

.PHONY: all test image push apply migrate restart seed status logs down secrets dev-db

all: test push apply migrate restart

test: dev-db
	.venv/bin/pytest

dev-db:
	@docker start dasubi-pg >/dev/null 2>&1 || docker run -d --name dasubi-pg --restart unless-stopped -p 127.0.0.1:55432:5432 \
	  -e POSTGRES_PASSWORD=dev -e POSTGRES_USER=dasubi -e POSTGRES_DB=dasubi postgres:17-alpine >/dev/null
	@for i in $$(seq 30); do docker exec dasubi-pg pg_isready -U dasubi >/dev/null 2>&1 && break; sleep 1; done

image:
	docker build -t $(IMAGE) .

push: image
	docker push $(IMAGE)

k8s/local/secrets.env:
	@pw=$$(openssl rand -hex 16); sk=$$(openssl rand -hex 32); umask 077; \
	printf 'POSTGRES_PASSWORD=%s\nDATABASE_URL=postgresql://dasubi:%s@postgres:5432/dasubi\nDJANGO_SECRET_KEY=%s\n' $$pw $$pw $$sk > $@
	@echo "作成: $@"

apply: k8s/local/secrets.env
	kubectl apply -k k8s/local
	kubectl -n $(NS) rollout status statefulset/postgres --timeout=120s

migrate:
	-kubectl -n $(NS) delete job migrate --ignore-not-found
	kubectl apply -f k8s/migrate-job.yaml
	kubectl -n $(NS) wait --for=condition=complete job/migrate --timeout=180s
	kubectl -n $(NS) logs job/migrate | tail -5

restart:
	kubectl -n $(NS) rollout restart deploy/web
	kubectl -n $(NS) rollout status deploy/web --timeout=120s

seed:
	kubectl -n $(NS) exec deploy/web -- python manage.py setup_performance --demo
	kubectl -n $(NS) exec deploy/web -- python manage.py import_seats data/seats-geigeki-concert.csv --apply

status:
	kubectl -n $(NS) get pods,svc,ingress,cronjob

logs:
	kubectl -n $(NS) logs deploy/web --tail=100

down:
	kubectl delete -k k8s/local
