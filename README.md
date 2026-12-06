# Pulse Mobile

ШІ-помічник для Android (Kivy): чат зі стрімінгом, пошук в інтернеті (DuckDuckGo),
генерація картинок (`/img опис`), персони, вибір мови, історія чату.
Працює з **Ollama** (на твоєму ПК у домашній мережі) або з будь-яким **OpenAI-сумісним API**.

## Перший запуск
1. Відкрий **Налаштування**.
2. Ollama: вкажи `http://IP_ТВОГО_ПК:11434`. На ПК запусти Ollama з `OLLAMA_HOST=0.0.0.0`.
   Або обери `openai`, встав адресу API та ключ.
3. «Завантажити список моделей» → обери модель → **Зберегти**.

Довге натискання на повідомлення копіює текст.

## Запуск на ПК для тесту
    pip install -r requirements.txt
    python main.py

## Збірка APK
Автоматично: кожен push у `main` запускає GitHub Actions. APK буде в
**Actions → останній запуск → Artifacts → Pulse-apk**. Тег `v1.0.0` створює Release з APK.

Локально (Linux/WSL): `pip install buildozer && buildozer android debug`.
