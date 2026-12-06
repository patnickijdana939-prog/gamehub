GAMEHUB LITE — Telegram Mini App

Файли:
- main.py — Flask API + Telegram Bot API polling (без aiogram/FastAPI/Pydantic)
- static/index.html — інтерфейс Mini App
- requirements.txt — легкі залежності
- runtime.txt — Python 3.12.8
- render.yaml — конфігурація Render

ДЕПЛОЙ НА RENDER:
1. Завантаж усі файли в GitHub, зберігаючи папку static/index.html.
2. Створи Web Service з цього репозиторію.
3. Build Command: pip install -r requirements.txt
4. Start Command: gunicorn main:app --workers 1 --threads 8 --timeout 120
5. Environment Variables:
   BOT_TOKEN = новий токен від @BotFather
   WEBAPP_URL = HTTPS URL твого Render сервісу
6. Після деплою відкрий бота й надішли /start.

ВАЖЛИВО:
- Якщо старий токен надсилався в чат, відклич його через @BotFather командою /revoke і використовуй новий.
- Не публікуй токен у GitHub або чаті.
- Дані й баланси зберігаються в пам'яті та скидаються після перезапуску сервісу.
- Безкоштовний Render може засинати після неактивності.
- Це тестова гра з віртуальними монетами, без реальних платежів.
