#!/usr/bin/env bash
# Render 的 Build Command：./build.sh
# Render 免費方案沒有持久磁碟，每次部署都是全新的檔案系統，所以靜態檔每次都要重建。
# 資料庫由環境變數 DATABASE_URL 指定（Neon），資料會保留；下面的步驟重複執行也不會重複建立。
set -o errexit
set -o pipefail

pip install -r requirements.txt

python manage.py collectstatic --noinput

database_url="${DATABASE_URL:-}"
if [ -z "${database_url//[[:space:]]/}" ]; then
    echo "WARNING: 沒有設定 DATABASE_URL，會用 SQLite；帳號與資料在重新部署或休眠後會消失。" >&2
fi

python manage.py migrate --noinput

# fetch_comics 依賴外部網站，可能連不上或改版。
# 首頁在沒有資料時仍可正常顯示（只是清單是空的），所以失敗時只印警告、不讓部署失敗。
# 有 timeout 指令就限制最多 300 秒，避免卡住整個 build。
FETCH_CMD=(python manage.py fetch_comics)
if command -v timeout >/dev/null 2>&1; then
    FETCH_CMD=(timeout 300 "${FETCH_CMD[@]}")
fi
if ! "${FETCH_CMD[@]}"; then
    echo "WARNING: fetch_comics 失敗（外部網站連不上或改版），首頁暫時沒有漫畫資料；部署繼續。" >&2
fi

FETCH_CMD=(python manage.py fetch_videos)
if command -v timeout >/dev/null 2>&1; then
    FETCH_CMD=(timeout 300 "${FETCH_CMD[@]}")
fi
if ! "${FETCH_CMD[@]}"; then
    echo "WARNING: fetch_videos 失敗，影片只顯示內建的集數；部署繼續。" >&2
fi

# 管理員帳號：只有在 Render 環境變數同時設了 DJANGO_SUPERUSER_USERNAME 與
# DJANGO_SUPERUSER_PASSWORD 時才建立（DJANGO_SUPERUSER_EMAIL 可不設）。
# 帳號已存在就略過；建立失敗代表設定有誤，讓 build 失敗以便察覺。
if [ -n "${DJANGO_SUPERUSER_USERNAME:-}" ] && [ -n "${DJANGO_SUPERUSER_PASSWORD:-}" ]; then
    export DJANGO_SUPERUSER_EMAIL="${DJANGO_SUPERUSER_EMAIL:-}"
    if python manage.py shell --no-imports -c "import os, sys; from django.contrib.auth import get_user_model; sys.exit(0 if get_user_model().objects.filter(username=os.environ['DJANGO_SUPERUSER_USERNAME']).exists() else 1)"; then
        echo "管理員帳號 ${DJANGO_SUPERUSER_USERNAME} 已存在，略過建立。"
    else
        python manage.py createsuperuser --noinput
    fi
else
    echo "WARNING: 未設定 DJANGO_SUPERUSER_USERNAME／DJANGO_SUPERUSER_PASSWORD，略過建立管理員帳號。" >&2
    echo "WARNING: 全站都要登入，資料庫裡若還沒有帳號，就沒有人進得去。" >&2
fi
