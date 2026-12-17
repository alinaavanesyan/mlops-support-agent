# Демонстрация и воспроизведение

## Защита без платных запросов

Из корня клона выполните `make env`, `make up`, `make health`. Нужен доступ к реестрам
и модели E5 при первой сборке. PostgreSQL, индекс, embeddings, NimbusDesk и traces
должны быть ok. В [Jaeger](http://localhost:16686) выберите nimbusdesk-agent.
Сохранённые ниже трассы эксперимента находятся в JSON, у них отдельный экспортёр.

1. `make rag-smoke` проверяет поиск по dev на настоящей E5.
   Сравните с [сохранённым ответом с источником](../reports/results-v3/candidate/eval-03-1.json)
   и [проверкой текущего состояния](../reports/results-v3/candidate/eval-08-1.json).
2. [Трасса потери ответа](../reports/results-v3/candidate/eval-17-1.json) содержит два повтора и одну запись.
   `make regression` проверяет доступ, отмену, память и повтор подтверждения после потери
   HTTP-ответа. Команда `make test` выполняет полный набор. В [примере памяти](../reports/results-v3/baseline/eval-11-1.json)
   видны запись, перезапуск, новый диалог и ответ со ссылкой на memory-1.
3. `make demo` выполняет живой сценарий NimbusDesk. Создаёт **одно** тестовое
   обращение в локальном томе и проверяет повтор и отказ другому пользователю.
4. `make release-demo` поднимает изолированную схему PostgreSQL, два HTTP-сервера
   и настоящий индекс. Только планировщик и проверяющий заменены фиксированными
   JSON-ответами. Три хода в одном диалоге должны показать baseline → candidate →
   baseline, history_turns 0 → 1 → 2. Затем в копии корпуса sso v1 заменяется v2.
   Проверьте `artifacts/rollback.json`. Оригинал корпуса остаётся прежним.
   Поле reseed показывает сохранность одного обращения после повторной загрузки.
5. `make verify-results` без ключа и Docker проверяет версии, полноту артефактов и
   пересчитывает решение. Для переключения рабочего стенда выполните
   `make switch CONFIG=candidate` или `make switch CONFIG=baseline`.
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
make eval CONFIG=baseline RUN=round1
make eval CONFIG=candidate RUN=round1
make summarize RUN=round1
```

Первый summarize без оценок создаёт `artifacts/round1/reviews.template.json` и
завершается с сообщением о недостающих оценках. Просмотрите для каждого запроса
answer, citations, tool_results, events, trace и db в соответствующем JSON.
Заполните complete и supported (0/1) и note по [шкале](../reports/experiment.md).
Сохраните как reviews.json рядом с шаблоном, оставив request_id без изменений.
Посмотрите образец в [сданной разметке](../reports/results-v3/reviews.json).
Повторите `make summarize RUN=round1`. В следующих командах используйте напечатанный
load target, изменив значение VERSION при необходимости.

```bash
VERSION=candidate
make load CONFIG="$VERSION" RUN=round1 CONCURRENCY=1
make load CONFIG="$VERSION" RUN=round1 CONCURRENCY=4
make load CONFIG="$VERSION" RUN=round1 CONCURRENCY=8
python3 tools/summarize.py artifacts/round1 --gate
```

Дополнительная команда `make write-demo CONFIG=candidate RUN=round1` использует
те же тестовые сервисы и счётчик бюджета. Это отдельный платный пример с полями
заявки и контролируемой потерей ответа. При успехе в журнале одно ticket.created и
два ticket.replayed. Этот пример в метрики не включается.

Для каждого нового эксперимента меняйте RUN. Повтор команды eval пропускает
существующие попытки. Заново измерить тот же уровень в той же папке нельзя.
У всего RUN общий файл budget.json. По умолчанию BUDGET=1.88 в долларах.
Перед вызовом резервируется оценка сверху по размеру запроса и лимиту вывода.
После ответа сумма уточняется по usage, при неизвестной цене вызов блокируется,
при потере usage сохраняется резерв. Это локальное ограничение по настроенным
ценам. Фактическое списание определяет провайдер.
