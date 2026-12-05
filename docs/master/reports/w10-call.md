# w10-call: контракт вызова Claude (задача A проекта w9-overlay)

Дата: 2026-12-05. Ветка `claude/w10-call-6fe65e` от `main` = `0bb6df8`. Статус: **ГОТОВО С ОГОВОРКАМИ** — **замера ответа нет** (ни времени до первого текста, ни до `result`): вход CLI `claude` у владельца протух. Мастер попросил владельца войти заново и разрешил после этого 1–2 запуска smoke сверх лимита.

## Что нужно от владельца

Выполнить `claude` в PowerShell и `/login`, потом один запуск:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/ask_claude_smoke.ps1 -Sample C:\My\Projects\poe2-mcp\docs\master\reports\samples\ctrlc-en-ring-rare.txt -Python C:\My\Projects\poe2-mcp\venv\Scripts\python.exe
```

Это закроет: вход по подписке вместе с `--setting-sources project`, время до первого текста и до `result`, вызовы инструментов, вид ответа.

## Сделано

- `docs/overlay/README.md` — точный argv, env, stdin, замеры, список инструментов. **Задаче B брать отсюда, а не из §3.**
- `docs/overlay/prompt.md`, `docs/overlay/poe2-mcp.example.json`.
- `scripts/ask_claude_smoke.ps1`. `*.ps1` стоит в `.gitignore`, добавлен через `git add -f`.
- `skills/poe2-reasoning/SKILL.md`, пункт (б)7: `steps` (старый текст говорил, что цепочки не считаются).

## Отличия от §3/§4 проекта (для задачи B)

1. MCP-вход — `src/mcp_server.py`, не `launch.py` (медиана старта 12.0 с против 24.8 с).
2. env: `MCP_TIMEOUT=60000`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`; убрать `ANTHROPIC_*` и унаследованные `CLAUDE_CODE_*`.
3. `--setting-sources project` подтверждён (плагины и хуки пользователя не грузятся); `--settings disableAllHooks` не нужен. Изоляция **частичная** (см. «Правки по ревью», п. 3).
4. Из списка инструментов убран `market_trend` (до 8 загрузок за вызов).
5. Ошибка входа приходит как `subtype: "success"`, `is_error: true`: смотреть `is_error`.

## Оговорки

- `currency_price`, `unique_price`, `craft_profit`, `evaluate_item` на холодном кэше делают больше одного внешнего запроса (числа в README). Условие задачи «не больше одного» буквально не выполняется; оставлены, потому что без них нет цены. Решение за мастером.
- «Один `evaluate_item` на нажатие» держится только на подсказке.
- Замеры сняты при загрузке CPU 100 %.
- `claude -p` запускался 10 раз (лимит задачи): 2 отклонены на разборе аргументов, 8 дошли до `init` с `is_error`, `cost_usd=0`, подписка не расходовалась. В 2 из них изоляция намеренно снята (`-SettingSources none`) ради сравнения: это отличие от «только флагов §3», в одном из них выполнились SessionStart-хуки владельца.

## Проверки

`pytest tests/` → 1316 passed, 58 skipped. `black --check` и `isort --check-only` зелёные.

## Передача дел

- Следующее: после входа запустить smoke, дописать два замера в таблицу «Timings» README, проверить `permission_denials` и ответ; при желании сравнить `-Model sonnet`.
- Возможное улучшение задержки: все 54 схемы уходят модели (`--allowedTools` не скрывает), старт MCP 7–19 с на каждое нажатие. Не мерилось и не менялось.
