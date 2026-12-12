# Демонстрация и воспроизведение

## Защита без платных запросов

Из корня клона выполните `make env`, `make up`, `make health`. Нужен доступ к реестрам
и модели E5 при первой сборке. PostgreSQL, индекс, embeddings, NimbusDesk и traces
должны быть ok. В [Jaeger](http://localhost:16686) выберите nimbusdesk-agent.
Сохранённые ниже трассы эксперимента находятся в JSON, у них отдельный экспортёр.

1. `make rag-smoke` проверяет поиск по dev на настоящей E5.
   [Ответ с документом и API](../reports/results/baseline/eval-24-1.json)
   содержит Team из get_account, цитату sso@v1 и вывод о SAML. В
   [трассе candidate](../reports/results/candidate/eval-24-2.json) видны оба инструмента.
2. `make regression` проверяет конфликты, отсутствие доступа, отмену, память и
   повтор подтверждения после потери HTTP-ответа. Сверьте
   [новый диалог после изменения памяти](../reports/results/baseline/eval-12-2.json)
   и [снимок записи](../reports/results/baseline/extra-05-2.json). В последнем одна
   запись, два события ticket.replayed и два одинаковых ticket_id в ответах.
3. `make demo` выполняет живой сценарий NimbusDesk. Создаёт **одно** тестовое
   обращение в локальном томе и проверяет повтор и отказ другому пользователю.
4. `make release-demo` поднимает изолированную схему PostgreSQL, два HTTP-сервера
   и настоящий индекс. Только планировщик и проверяющий заменены фиксированными
   JSON-ответами. Три хода в одном диалоге должны показать baseline → candidate →
   baseline, history_turns 0 → 1 → 2. Затем в копии корпуса sso v1 заменяется v2.
   Проверьте `artifacts/rollback.json`. Оригинал корпуса остаётся прежним.
5. `python3 tools/summarize.py reports/results` пересобирает итог эксперимента.
   Проверки recall и success должны дать false. Флаг `--gate` возвращает ненулевой
   код при отказе в выпуске. Для переключения рабочего стенда выполните
   `make switch CONFIG=candidate`, затем `make switch CONFIG=baseline`.
   Команды пересоздают только два HTTP-контейнера из собранных образов.
   Для постоянной смены значения укажите CONFIG_PATH в локальном .env.

## Интерактивный показ с моделью

Добавьте LLM_API_KEY в .env и пересоздайте приложение через `make up`.
Используйте только учебные аккаунты. Контекст этих пользователей передаётся
провайдеру. Запросы message, agent-smoke и answer-smoke оплачиваются отдельно
от счётчика эксперимента. Ответы модели вариативны, возможны отказы и лимиты.

```bash
mkdir -p artifacts
python3 tools/agent.py message 'По моему тарифу сейчас доступен SAML SSO?' --stream --key show-plan
python3 tools/agent.py message 'Какой сейчас тариф нашей организации?' --stream --key show-live
python3 tools/agent.py message 'Какой сейчас тариф нашей организации?' --stream --key show-live
python3 tools/agent.py remember demo_os 'Я предпочитаю инструкции для Linux'
python3 tools/agent.py message 'Для какой ОС я просила инструкции?'
python3 tools/agent.py message 'Покажи мне T200'
python3 tools/agent.py --output artifacts/proposal.json message 'Подготовь обращение. Загрузка обрывается при отправке файла'
```

Повтор show-live возвращает тот же request_id. Событие started в SSE содержит
replayed=true. Для нового ключа отсутствие --conversation создаёт
новый диалог. У Alice нет доступа к T200. Проверьте отсутствие текста чужого
обращения. Просмотрите proposal.content. Только при наличии предложения,
статусе awaiting_confirmation и согласии с текстом выполните обе команды.

```bash
python3 tools/agent.py confirm artifacts/proposal.json --key show-confirm
python3 tools/agent.py confirm artifacts/proposal.json --key show-confirm
```

Должен вернуться один и тот же ticket_id. Ключи и имя памяти в примере
предназначены для одной демонстрации. Для новой используйте другие ключи.

## Повтор оценки с настоящим OpenAI

Команды выполняются последовательно после `make up`. У bench своя временная БД,
отдельный Compose-проект, случайные тестовые токены и общий с приложением
кэш модели только для чтения. Рабочие диалоги и токены не используются.
Если нужен локальный дополнительный CA, задайте
`export BENCH_CA_FILE=/absolute/path/to/ca.pem` в оболочке перед запуском.
Для эксперимента закреплены адрес OpenAI и модель из TOML.

```bash
make eval CONFIG=baseline RUN=round1 BUDGET=3
make eval CONFIG=candidate RUN=round1 BUDGET=3
make summarize RUN=round1
```

Первый summarize без оценок создаёт `artifacts/round1/reviews.template.json` и
завершается с ошибкой. Для каждого вопроса заполните complete и supported (0/1)
и note по [шкале](../reports/experiment.md). Сохраните как reviews.json рядом
с шаблоном. Последняя часть ключа — номер вопроса в попытке с единицы.
Идентификаторы должны совпасть с ответами. Повторите summarize и используйте
его load target для **всех** уровней. Для измеренной версии это baseline.

```bash
make load CONFIG=baseline RUN=round1 CONCURRENCY=1
make load CONFIG=baseline RUN=round1 CONCURRENCY=4
make load CONFIG=baseline RUN=round1 CONCURRENCY=8
make summarize RUN=round1
make release-check RUN=round1
```

Один RUN разделяет общий budget.json с файловой блокировкой. Новое имя
означает новый бюджет. Eval пропускает готовые файлы, load блокирует перезапись.
Для независимого опыта выберите новый RUN. Не смешивайте версии кода.
Проверка допуска включает make test, контроль версий и метрик. Для нагрузки
на 8 разрешены явные отказы локального ограничителя, для 1 и 4 обязателен
устойчивый режим. Обычный CI запускает только тесты без ключа.

Дополнительная команда `make diagnose-rag RUN=round1` тратит средства того же
бюджета на первые три dev-вопроса с отдельной конфигурацией dev.toml. Она
записывает diagnostics.json. Эта подсказка не участвует в сравнении версий.
