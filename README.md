# dasubi-ticket

オーケストラ・ダスビダーニャ第33回定期演奏会（2027年2月7日、東京芸術劇場コンサートホール）のための、指定席チケットの申込・販売・当日受付のシステム。

- 招待: 団員などが招待クーポンで座席を取り、マイチケットから1席ずつ招待客のメールアドレスへ「譲渡」する。招待客はログイン不要で、届いたメール（QR・受付用番号）を受付で見せるだけ。
- 一般販売: 座席を選び、Stripe Checkout（カードのみ）で購入する。返金なし。
- 当日受付: スマホのカメラで QR を読む、または受付用番号・座席・名前で探して入場を記録する。
- 管理: 集計、座席の状況、クーポン、座席ブロック、取消、メール再送、受付名簿 CSV。

利用者にはメールしか使わない高齢の方も多い前提で、文字とボタンを大きく、手順を少なくしている。

## 構成

- Django 5.2 + PostgreSQL 17。画面はサーバーで描き、JavaScript は座席表（`app/static/js/seatmap.js`）と QR 読取り（`checkin.js`、iOS 用に [jsQR](https://github.com/cozmo/jsQR) を同梱。Apache-2.0）だけ。
- 本番: Google Cloud（Cloud Run、Cloud SQL、Cloud Scheduler、Secret Manager）。メールは Amazon SES（Cloud Run のサービスアカウントの ID トークンで AWS のロールを引き受ける。アクセスキーは使わない）。
- 手元: k3s（Kustomize）+ Mailpit。

```
app/
  config/          設定 (すべて環境変数から)、SES の送信バックエンド
  accounts/        利用者・メールの認証リンク・Google ログイン (OIDC)・セッションの期限
  tickets/
    models.py      公演・座席・クーポン・注文・チケット・送信待ちメール・Stripe のイベント
    services.py    招待の申込・譲渡・取消・受付 (在庫やクーポン残数はロックと DB 制約で守る)
    payments.py    一般販売 (仮押さえ・Checkout Session・発券・解放・照合・Webhook)
    mailer.py      送信待ちキュー (業務データと同じトランザクションで登録し、コミット後に送信・再試行)
    render.py      QR 画像・印刷用 PDF
    tests/         pytest (PostgreSQL で実行。競合はスレッドで再現)
data/              座席 CSV (1,999 席)
tools/             劇場の座席表 PDF から座席 CSV を作るスクリプト
k8s/               k3s 用の Kustomize
deploy/gcp.sh      Cloud Run へのデプロイ
```

## 設計で気をつけたところ

| 事柄 | どうしているか |
|---|---|
| 二重販売 | 「同じ席に有効なチケットは1枚」という部分一意制約 + 座席行を一定順序でロック。クーポン残数も行ロック |
| 申込の二重送信 | 画面ごとの request_key で、同じ送信は同じ注文を返す |
| ログイン | パスワードなし。メールの認証リンクのトークンは URL のフラグメント（`#t=`）に入れ、ログや Referer に残さない。GET では消費せず、確認ボタンの POST で1回だけ消費。DB にはハッシュのみ |
| Google ログイン | Authlib（PKCE・state・nonce・ID トークン検証）。issuer + sub で識別し、メールアドレスが同じでも自動では結び付けない |
| 譲渡 | 譲渡先の変更・取りやめで QR と受付用番号を作り直し、古いコードは受付で「無効（再発行済み）」と表示 |
| 受付 | 条件付き UPDATE で、同じ QR を同時に読んでも入場は1回 |
| メール | 送信待ちキュー。失敗は時間をおいて再試行。再試行で発券し直さない |
| 一般販売 | 支払いへ進むと仮押さえ（30分以上）。要求内容の指紋を含む冪等キーで Checkout Session を作成。Webhook（生の本文で署名検証）・戻り画面・定期の照合のどこから来ても、注文行のロックの下で金額・通貨・セッション・本番/テストを確かめて1回だけ発券。解放は Stripe で「未払いのまま期限切れ」を確かめてから。Stripe と通信できなければ解放を保留 |
| CSV | 表計算ソフトで数式として扱われないよう、先頭の `= + - @` を無効化 |

## 手元で動かす

前提: Python 3.12、Docker。

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
make test        # PostgreSQL のコンテナ (127.0.0.1:55432) を起動してテスト
```

k3s で動かす（`localhost:5000` のレジストリと Traefik がある前提）:

```bash
export KUBECONFIG=$HOME/.kube/config
make             # テスト → build/push → 適用 → マイグレーション → 再起動
make seed        # 公演・座席・テスト用クーポンを登録
```

- サイト: http://dasubi-ticket.localhost/ 、送ったメール（Mailpit）: http://mail.dasubi-ticket.localhost/
- 一般販売を手元で試すには、`k8s/local/secrets.env` に Stripe のテストキー（`STRIPE_SECRET_KEY`）と `stripe listen --print-secret` の値（`STRIPE_WEBHOOK_SECRET`）を書き、`stripe listen --forward-to http://dasubi-ticket.localhost/stripe/webhook/` を動かす。

主な管理コマンド: `setup_performance`、`import_seats`、`create_coupon`、`set_sales`、`send_outbox`（照合とメール再送の定期処理）、`create_totp`、`check_mail`、`reset_test_data`。

## 座席データ

`data/seats-geigeki-concert.csv` は、東京芸術劇場が公開している座席表 PDF から `tools/extract_seats.py` で作った（座席の枠と番号の位置、列記号から判定）。座席表の内訳（階・区分ごとの席数、合計 1,999 席）と一致することをスクリプト自身が確かめる。座席表 PDF そのものはリポジトリに含めていない。実際の運用では、主催者が会場の資料と照合して販売対象・ブロックを決める。

## ライセンス

MIT（`LICENSE`）。`app/static/js/vendor/jsQR.js` は Apache License 2.0。
