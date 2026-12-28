# Тестування AI-Cleaner

> English version: [TESTING.md](../../TESTING.md)

Усі перевірки ізольовані — ваші реальні файли не зачіпаються.

## 1. Живий тест у чаті `agy` (пісочниця в `/tmp`)

```bash
cd ~/ai-cleaner
python3 demo_sandbox.py --dir /tmp/ai-cleaner-try   # створити тестовий хаос
./start.sh /tmp/ai-cleaner-try                      # відкрити agy (сам почне Хвилю 1)
```

Далі прямо в чаті `agy`:
* Перегляньте коротке зведення по 3 папках (`Projects/`, `_TO_SORT/`, `_REVIEW_TRASH/`).
* Напишіть **«Так»** і підтвердіть запуск перенесення.
* Перевірте результат у Finder: `open /tmp/ai-cleaner-try`.
* Для перевірки відкату напишіть у чаті **«Відкоти назад»**.
* За потреби приберіть тестову папку вручну: `rm -rf /tmp/ai-cleaner-try`.

## 2. Автоматична перевірка скриптів (за 2 секунди)

```bash
# Повний прогін (scan -> inspect -> dry-run -> execute -> rollback), автоприбирання в /tmp
python3 demo_sandbox.py --self-check

# Юніт-тести (хук безпеки, сканер, інспектор, виконавець і відкат)
python3 -m unittest discover -s tests -v
```

## 3. Запуск `agy` без автостарту

```bash
./start.sh --no-auto /tmp/ai-cleaner-try
```
