# Discord Quest Auto-Completer Bot

Gói mã nguồn sẵn sàng đẩy lên **GitHub** và deploy lên **Railway**.

## Danh sách file
- `bot.py` — Mã nguồn chính của Discord Bot (hỗ trợ `DISCORD_BOT_TOKEN` và `DATA_DIR`)
- `emojis.py` — Bộ custom emoji dùng trong giao diện panel
- `requirements.txt` — Thư viện Python cần thiết (`discord.py>=2.5.0`, `curl_cffi`, `websockets`, ...)
- `config.json` — Cấu hình kênh quest / log mặc định
- `Procfile` & `railway.toml` — Cấu hình để Railway tự động chạy `python bot.py`
- `.gitignore` — Chặn upload `.env`, `__pycache__/`, `quest_history.json` lên GitHub
- `.env.example` — Mẫu biến môi trường

## Cách upload lên GitHub & Deploy lên Railway

1. Tạo một Repository mới trên GitHub (khuyên chọn **Private**).
2. Upload toàn bộ các file trong thư mục này lên repository (không đẩy file `.env` chứa token thật).
3. Vào [Railway](https://railway.app) → **New Project** → **Deploy from GitHub repo** → chọn repo vừa tạo.
4. Vào tab **Variables** của service và thêm biến môi trường:
   - `DISCORD_BOT_TOKEN` = `<token bot Discord của bạn>`
   - `NONECAP_API_KEYS` = `nc_live_key1,nc_live_key2,nc_live_key3` *(tùy chọn — có thể điền nhiều key cách nhau dấu phẩy, hoặc tách `NONECAP_API_KEY_1`, `NONECAP_API_KEY_2`, ...; bot tự kiểm tra credit qua `GET /v1/me` khi user nhấn Auto Quest QR và tự xoay sang key còn credit)*
5. *(Khuyên dùng)* Nếu muốn giữ cấu hình `/setquestchannel` và lịch sử `quest_history.json` sau mỗi lần redeploy:
   - Trên Railway bấm **+ Add Volume** → Mount Path: `/data`
   - Thêm biến môi trường: `DATA_DIR=/data`
6. Kiểm tra tab **Deploy Logs** thấy `✅ Bot online` và `✅ Synced 2 command(s)` là thành công.
