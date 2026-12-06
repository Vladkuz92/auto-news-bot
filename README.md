# Авто-новости в Telegram (@CarlifeAvtonov)

Бот сам собирает свежие автоновости из RSS мировых автосайтов, Google Gemini выбирает самую обсуждаемую
историю и пишет пост на украинском. Работает на GitHub Actions — компьютер включать не нужно.

## Расписание (по Берлину) — 10 постов в день
- 📰 9:00, 15:00, 18:00, 21:00 — новость: сухой факт + живое обсуждение
- 🇺🇦 12:00 — рубрика для украинцев: авторынок Украины и ЕС (растаможка, цены, ПДР, штрафы, правила ЕС)
- 😁 10:30, 13:30, 16:30, 19:30, 21:30 — короткий живой пост с иронией

## Секреты (Settings → Secrets and variables → Actions)
- `TELEGRAM_BOT_TOKEN` — токен бота из @BotFather
- `TELEGRAM_CHANNEL` — `@CarlifeAvtonov`
- `GEMINI_API_KEY` — ключ Gemini (aistudio.google.com/apikey)

## Ручной запуск
Actions → «Auto news to Telegram» → Run workflow → выбрать вид поста (`news / ukraine / lively`).
Галочка «Пробный запуск» — пост только появится в логе, в канал не уйдёт.

## Где что менять в `bot.py`
- `NEWS_TIMES`, `UKRAINE_TIMES`, `LIVELY_TIMES` — расписание;
- `FEEDS`, `UKRAINE_FEEDS` — источники;
- `pick_prompt`, `NEWS_TASK`, `LIVELY_TASK`, `UKRAINE_EXTRA` — тексты для ИИ;
- `CHANNEL_TAG` (`#CarNews`), `tag_line` — хештеги; `format_post` — вид поста.
