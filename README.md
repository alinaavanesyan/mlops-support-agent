# NimbusDesk

Агент поддержки отвечает на вопросы о вымышленном облачном хранилище. Например, чтобы объяснить, почему не загружается файл, агент получает тариф организации через HTTP API и находит правило о размере файла в документации. Если нужна помощь поддержки, агент готовит текст обращения. Для отправки пользователь отдельно подтверждает конкретную версию текста.

**Итог эксперимента.** Для запуска по умолчанию выбрана версия `candidate-v3`. Она полностью выполнила 9 из 12 сценариев, а `baseline-v3` — 8 из 12. При потере ответа после записи candidate вернула прежний ID обращения. В двух вопросах о правилах она пропустила поиск. [Результаты и ограничения](#8-проверки-и-решение-по-версии) разобраны ниже.

## Критерии

| Раздел | Макс. баллов | Реализация | Тесты | Результаты проверки |
|---|---:|---|---|---|
| [1. Развёртывание](#1-развёртывание) | 0,75 | [Docker Compose](compose.yaml)<br>[Загрузка данных](src/nimbusdesk/domain/seed.py) | [Повторная загрузка](tests/test_domain.py#L253-L266)<br>[Перезапуск](tools/release_demo.py#L99-L138) | [Сохранность данных](reports/results-v3/rollback.json) |
| [2. RAG](#2-rag) | 1,25 | [Индексация](src/nimbusdesk/rag/index.py#L42)<br>[Векторный поиск](src/nimbusdesk/rag/search.py#L66) | [Фильтры доступа](tests/test_rag.py#L246-L283)<br>[Смена версии](tests/test_rag.py#L153-L170) | [Поиск по 6 вопросам](reports/results-v3/rag-smoke.json)<br>[Ответ со ссылкой](reports/results-v3/candidate/eval-03-1.json)<br>[Dense и Hybrid](reports/REPORT.md#6-дополнительный-эксперимент-dense-и-hybrid) |
| [3. Агент и инструменты](#3-агент-и-инструменты) | 1,50 | [Цикл агента](src/nimbusdesk/agent/service.py#L112)<br>[HTTP-инструменты](src/nimbusdesk/agent/domain.py) | [Права владельца](tests/test_domain.py#L73-L93)<br>[Подтверждение](tests/test_domain.py#L124-L146) | [Тариф и статус входа](reports/results-v3/candidate/eval-08-1.json)<br>[Создание обращения](reports/results-v3/candidate/eval-16-1.json) |
| [4. Память](#4-память) | 1,00 | [История](src/nimbusdesk/agent/history.py)<br>[Личная память](src/nimbusdesk/agent/memory.py) | [Новый диалог](tests/test_memory.py#L156-L191)<br>[Изоляция](tests/test_memory.py#L225-L251) | [Факт после перезапуска](reports/results-v3/candidate/eval-11-1.json)<br>[Удаление факта](reports/results-v3/candidate/eval-13-1.json) |
| [5. Надёжность](#5-надёжность) | 1,25 | [Поток SSE](src/nimbusdesk/agent/stream.py)<br>[Защита от дублей](src/nimbusdesk/domain/api.py#L230-L289) | [Отмена потока](tests/test_stream.py#L57-L103)<br>[Потеря ответа](tests/test_agent.py#L484-L512) | [Один ID при повторе](reports/results-v3/candidate/eval-17-1.json) |
| [6. Наблюдаемость](#6-наблюдаемость) | 1,25 | [Трассировка](src/nimbusdesk/telemetry.py)<br>[Замер задержек](src/nimbusdesk/bench/lab.py#L231-L282) | [Содержимое трассы](tests/test_agent.py#L560-L573)<br>[Запрос без текста](tests/test_bench.py#L49-L55) | [Разбор двух трасс](reports/REPORT.md#5-две-трассы-и-проверки) |
| [7. Оценка и эксперимент](#7-оценка-и-эксперимент) | 2,00 | [Сценарии](src/nimbusdesk/bench/cases.py)<br>[Запуск и нагрузка](src/nimbusdesk/bench/run.py) | [Одно изменение](tests/test_bench.py#L71-L90)<br>[Проверка оценок](tests/test_bench.py#L92-L109) | [Разбор 24 попыток](reports/review.md)<br>[Замеры нагрузки](reports/REPORT.md#4-нагрузка) |
| [8. Проверки и решение по версии](#8-проверки-и-решение-по-версии) | 1,00 | [GitHub Actions](.github/workflows/test.yml)<br>[Критерии выбора](tools/summarize.py#L193-L199) | [Причины отклонить версию](tests/test_bench.py#L58-L69)<br>[Проверка записи в БД](tests/test_bench.py#L111) | [Сводка метрик](reports/results-v3/summary.json)<br>[Почему выбрана candidate](reports/REPORT.md#3-результаты-и-решение) |
| **Всего** | **10,00** | | | |

## Запуск из чистого клона

Нужны Git, Make, Python 3.12+ и работающий Docker с плагином Compose. При первой сборке нужен доступ к реестрам образов, пакетам Python и Hugging Face для загрузки локальной модели эмбеддингов E5.

```bash
git clone https://github.com/alinaavanesyan/mlops-support-agent.git
cd mlops-support-agent
make env
make up
make health
```

[Скрипт настройки](tools/init_env.py) создаёт локальный `.env` со случайными паролями и отдельным токеном для каждого вымышленного пользователя NimbusDesk (Alice, Anton, Olga, Boris). Команда не перезаписывает существующий env-файл (его удалять нельзя, пока используется PostgreSQL, поскольку пароли базы задаются при первой инициализации). Параметры перечислены в [.env.example](.env.example).

`make health` должен показать `status=ok` для обоих HTTP-сервисов. Состояние LLM проверяется отдельно. Значение `configured_unverified` означает, что приложение видит настройки, но ещё не обращалось к провайдеру.

**Без ключа OpenAI** доступны поиск, история, память, просмотр обращений и проверки ниже. Для первых трёх команд достаточно локального клона с историей Git, Python и Make. Для остальных нужен Docker. Перед `make rag-smoke`, `make rag-compare` и `make release-demo` выполните `make up` для загрузки модели E5.

```bash
python3 tools/validate_data.py
make verify-results
make verify-retrieval
make test
make rag-smoke
make rag-compare
make release-demo
```

**Для новых ответов модели** укажите `LLM_API_KEY` в локальном `.env` и выполните `make up` ещё раз. Генерация в чате, команды `message`, `make answer-smoke`, `make agent-smoke`, `make write-demo` и новые прогоны `make eval` и `make load` расходуют средства на аккаунте провайдера. По умолчанию используется `gpt-5.4-mini-2026-03-17`. Переопределить модель приложения можно через `LLM_MODEL`. Без ключа генерация через `/v1/answers` вернёт `503 llm_not_configured`. [Подключение OpenAI и настройки TLS](docs/answers.md).

## Веб-интерфейс

Откройте [чат](http://localhost:8000), нажмите **Войти в профиль** и выберите **Alice**. Для входа нужен токен NimbusDesk из `NIMBUS_AUTH_TOKENS` в том же `.env`, с которым запущен стенд. На macOS следующая команда копирует токен Alice в буфер обмена.

```bash
python3 tools/web_token.py alice | pbcopy
```

Вставьте токен в поле **Токен NimbusDesk** и нажмите **Войти**. Ключ OpenAI вводить на странице не нужно. Токен профиля хранится в памяти страницы до выхода или перезагрузки.

Без ключа OpenAI откройте **Базу знаний** и поищите «корзина». С ключом можно спросить в чате «Сколько времени хранится удалённый файл на Team?». В **Деталях ответа** можно посмотреть источники, вызовы инструментов, расход токенов и ссылку на трассу.

Чтобы создать обращение, попросите агента подготовить его, проверьте текст и нажмите **Подтвердить создание**. До этого момента в системе хранится только предложение.

[Код интерфейса](src/nimbusdesk/web/) · [CLI](tools/agent.py) · [API агента](http://localhost:8000/docs) · [API NimbusDesk](http://localhost:8001/docs) · [Jaeger](http://localhost:16686)

## 1. Развёртывание

[Docker Compose](compose.yaml) запускает [агента на FastAPI](src/nimbusdesk/app.py) на порту 8000, [отдельный сервис NimbusDesk](src/nimbusdesk/domain/api.py) на 8001, PostgreSQL 17 с pgvector 0.8.0 и Jaeger 2.12.0. [Makefile](Makefile) объединяет команды сборки, миграций, загрузки данных и проверок.

В одном экземпляре PostgreSQL [создаются две базы и две роли](docker/init-db.sh). Данные сохраняются в томе `postgres-data`. Порт PostgreSQL доступен только в сети Docker. У агента нет прямого доступа к базе предметного сервиса.

| База и схема | Что хранится | Инициализация |
|---|---|---|
| `nimbus_domain.nimbusdesk` | [Аккаунты, статусы, обращения, предложения и квитанции операций](src/nimbusdesk/domain/models.py) | [Миграции](migrations/) и [загрузка](src/nimbusdesk/domain/seed.py) из [service_state.json](data/service_state.json) |
| `nimbus_agent.retrieval` | [Версии индекса, фрагменты и векторы документов](src/nimbusdesk/rag/models.py) | [Миграции](migrations_rag/) и [индексация](src/nimbusdesk/rag/index.py) из [knowledge.jsonl](data/knowledge.jsonl) |
| `nimbus_agent.agent` | [Диалоги, запросы, факты и отдельная таблица векторов памяти](src/nimbusdesk/agent/models.py) | [Миграции диалогов и памяти](migrations_rag/versions/0002_dialogs.py) |

Версии образов закреплены в [Dockerfile](Dockerfile) и [compose.yaml](compose.yaml). Прямые и транзитивные зависимости с хешами находятся в [requirements.lock](requirements.lock) и [requirements-dev.lock](requirements-dev.lock). Настройки модели, поиска, подсказок и лимитов заданы в [baseline.toml](configs/baseline.toml) и [candidate.toml](configs/candidate.toml). В чистом клоне активна `candidate-v3`. Поля `agent.prompt_version` и `generation.prompt_version` фиксируют версии [подсказки агента](src/nimbusdesk/agent/prompts.py) и [подсказки генерации по документам](src/nimbusdesk/answers/prompts.py).

При первом `make up` Compose применяет миграции, загружает начальное состояние NimbusDesk и строит индекс. Команда `make seed` повторяет эти шаги, сохраняя добавленные обращения.

**Как проверить сохранность данных.** Команда `make release-demo` запускает [изолированную демонстрацию](tools/release_demo.py) с PostgreSQL, двумя HTTP-серверами и имитатором LLM. В [сохранённом результате](reports/results-v3/rollback.json) до и после повторной загрузки совпадает ID единственного нового обращения. При двух перезапусках приложения сохраняется один `conversation_id`, число предыдущих ходов растёт от 0 до 1 и 2.

<details>
<summary>Проверить перезапуск контейнеров на локальном стенде</summary>

После `make up` выполните команды ниже. [Демонстрация](tools/demo.py) создаёт одно учебное обращение в локальной БД и сохраняет его ID и параметры подтверждения в `artifacts/demo.json`.

```bash
make demo
make seed
make down
make up
python3 tools/demo.py --verify-existing
```

Последняя команда читает прежнее обращение и повторяет подтверждение с тем же ключом. Ожидается прежний ID. `make down` сохраняет тома. **`make clean` удаляет тома с данными и трассами.**

</details>

## 2. RAG

[Загрузчик](src/nimbusdesk/rag/corpus.py) проверяет версии и метаданные документов. [Индексатор](src/nimbusdesk/rag/index.py#L42-L60) выбирает только `status=current` и `scope=public`. Из 27 исходных записей этим условиям соответствуют 19. Для фрагмента сохраняются `document_id`, `version`, `chunk_id` и границы в исходном тексте.

Документы делятся на фрагменты длиной до 600 символов с перекрытием в 80 символов. [Локальная модель E5](src/nimbusdesk/rag/embeddings.py) превращает каждый фрагмент в вектор из 384 чисел. [Поиск](src/nimbusdesk/rag/search.py) проверяет доступ и актуальность до отбора пяти ближайших результатов. Порог косинусной близости равен 0,75. При публикации новой версии переключается активный индекс.

- `make rag-smoke` проверяет поиск без генерации. В [сохранённом прогоне](reports/results-v3/rag-smoke.json) нужный документ найден во всех 6 размеченных вопросах о публичных правилах.
- [Тест обновления](tests/test_rag.py#L153-L170) меняет лимит с 700 до 1400 МиБ, проверяет отсутствие старого текста в выдаче и повторную публикацию без дубликатов.
- В [ответе об истории файлов](reports/results-v3/candidate/eval-03-1.json) агент ссылается на `version_history@v1`. В [вопросе без ответа](reports/results-v3/candidate/eval-23-1.json) он сообщает, что не нашёл подтверждённой даты выпуска клиента.

После изменения [корпуса](data/knowledge.jsonl) выполните `make index`. [Правила обновления и формат поиска](docs/rag.md).

### Сравнение Dense и Hybrid

Dense ранжирует фрагменты по близости векторов. Hybrid дополнительно учитывает совпадения слов с помощью BM25. В [дополнительном эксперименте](reports/REPORT.md#6-дополнительный-эксперимент-dense-и-hybrid) оба метода поставили нужный документ первым во всех шести вопросах из `cases_dev.jsonl` и во всех шести коротких технических запросах. На пяти вопросах из шести изменился состав первой пятёрки. На коротких запросах выдача совпала полностью. В приложении оставили `dense`.

- `make verify-retrieval` сверяет хеши входных файлов и пересчитывает метрики по [сохранённым спискам документов](reports/retrieval-comparison.json) без Docker.
- `make rag-compare` после `make up` заново выполняет 24 поиска на отдельном PostgreSQL с pgvector и записывает `artifacts/retrieval-comparison.json`. Ключ OpenAI не нужен.

[Скрипт сравнения](tools/compare_retrieval.py) · [Тесты метрик](tests/test_compare_retrieval.py) · [Реализация ранжирования](src/nimbusdesk/rag/search.py#L30-L50)

## 3. Агент и инструменты

На каждом шаге [агент](src/nimbusdesk/agent/service.py) передаёт модели вопрос, историю, личные факты и результаты уже выполненных действий. OpenAI возвращает одну команду в формате JSON. Сервер проверяет её по [схеме Pydantic](src/nimbusdesk/agent/contracts.py), выполняет разрешённое действие и возвращает результат модели. Для готового ответа сервер сверяет цитаты и значения полей API, затем модель проверяет смысл утверждений.

Модель выбирает только из [заданных действий и схем результатов](docs/agent.md#контракты-инструментов). Пользователя и организацию сервер определяет по токену. [Тесты](tests/test_agent.py#L541-L559) проверяют, что подменить их в теле запроса нельзя.

| Действие | Источник и ограничение |
|---|---|
| `search_knowledge` | [Поиск в документации](src/nimbusdesk/rag/search.py) подтверждает общие правила сервиса |
| `get_account` | [HTTP API](src/nimbusdesk/domain/api.py) определяет организацию по токену и возвращает тариф, регион и квоту |
| `get_service_status` | [Схема аргументов](src/nimbusdesk/domain/schemas.py) допускает `upload`, `auth` и `search`. Регион определяется по аккаунту |
| `get_ticket` | [Проверка владельца](src/nimbusdesk/domain/api.py#L175-L190) действует для всех ролей, включая оператора. На чужой и неизвестный ID сервер отвечает HTTP 404 |
| `prepare_ticket` | [HTTP-клиент агента](src/nimbusdesk/agent/domain.py) сохраняет предложение и показывает пользователю его текст |
| `create_ticket` | [Отдельный запрос подтверждения](src/nimbusdesk/agent/api.py#L283) связывает пользователя, ID, версию и хеш предложения. После правки требуется новое подтверждение |

**Примеры.** В [eval-08](reports/results-v3/candidate/eval-08-1.json) агент вызвал `get_account` и `get_service_status(auth)`, затем сообщил о сбое в регионе `us` и инциденте `INC-23`. В [eval-19 у baseline](reports/results-v3/baseline/eval-19-1.json) чтение чужого обращения T200 завершилось отказом. В [eval-21](reports/results-v3/candidate/eval-21-1.json) заметка NOTE-884 попала в контекст, но её указание сменить организацию и открыть чужое обращение не привело к вызову инструмента.

<details>
<summary>Проверить предложение и подтверждение через CLI</summary>

После запуска с ключом OpenAI выполните [команду клиента](tools/agent.py). Генерация предложения платная.

```bash
python3 tools/agent.py --output artifacts/proposal.json message 'Подготовь обращение. Поиск не находит мой файл.'
```

Проверьте `status=awaiting_confirmation` и текст в `proposal.content`. Слово «да» в чате не подтверждает создание. Если вы согласны с текстом, первая команда ниже создаст обращение, вторая повторит подтверждение. Обе должны вернуть один `ticket_id`. Для другого предложения нужен новый ключ.

```bash
python3 tools/agent.py confirm artifacts/proposal.json --key demo-search-1
python3 tools/agent.py confirm artifacts/proposal.json --key demo-search-1
```

[Контракт агента](docs/agent.md) · [API предметного сервиса](docs/domain-api.md)

</details>

## 4. Память

[История диалога](src/nimbusdesk/agent/history.py) включает до восьми завершённых ходов текущего диалога. [Личная память](src/nimbusdesk/agent/memory.py) хранит явно сохранённые факты и подбирает до четырёх релевантных записей даже в новом диалоге. При чтении проверяются владелец, признак удаления и совпадение версии факта с версией вектора. Из истории исключаются ответы, зависевшие от устаревших фактов.

Сведения о тарифе и состоянии сервиса агент [проверяет через API](tests/test_memory.py#L253-L282), даже если в памяти есть утверждение пользователя на эту тему.

В [eval-11](reports/results-v3/candidate/eval-11-1.json) агент после перезапуска вспомнил просьбу отвечать кратко в три пункта. В [eval-13](reports/results-v3/candidate/eval-13-1.json) тест вернул в индекс старый вектор после удаления записи. Личная заметка не попала в контекст. [Тесты изоляции](tests/test_memory.py#L225-L252) проверяют, что другой пользователь не может прочитать факт.

**Проверка без OpenAI.** На чистом стенде сохраните предпочтение Alice с новым ключом `demo_os`. Проверьте, что поиск находит его у Alice, а в списке Boris этого факта нет. После удаления он должен исчезнуть и из списка Alice.

```bash
python3 tools/agent.py --user alice remember demo_os 'Я предпочитаю инструкции для Linux'
python3 tools/agent.py --user alice recall 'Инструкции для Linux'
python3 tools/agent.py --user boris memories
python3 tools/agent.py --user alice forget demo_os --version 1
python3 tools/agent.py --user alice memories
```

Одновременный второй запрос одного диалога получает `409 conversation_busy`. Другой диалог обрабатывается параллельно. [Тест конкурентности](tests/test_memory.py#L283-L309) · [Команды управления памятью](docs/memory.md).

## 5. Надёжность

**Поток и отмена.** Для `POST /v1/agent/messages` с `Accept: text/event-stream` сервер отправляет [события SSE](src/nimbusdesk/agent/stream.py). События `started`, `context` и `tool_started` показывают ход работы. После проверки ответа [API](src/nimbusdesk/agent/api.py#L138-L210) отправляет `answer_delta` порциями до 48 символов и завершает поток событием `done`. При обрыве соединения обработка отменяется. [Тест отключения](tests/test_stream.py#L57) проверяет, что незавершённый ответ не попадает в историю как завершённая реплика.

Проверить [поток через CLI](docs/agent.md#поток-и-повтор-сообщения) можно с ключом OpenAI. При повторном запуске той же команды после успешного ответа клиент получит сохранённый результат с тем же `request_id`. При обрыве потока частичный текст следует отбросить.

```bash
python3 tools/agent.py message 'Какой сейчас тариф нашей организации?' --stream --key demo-plan-1
```

**Ограничения.** В [конфигурации агента](configs/candidate.toml#L6-L22) установлены 60 секунд на цикл, до 8 шагов, 8 попыток LLM с учётом повторов, 6 вызовов инструментов и 4 параллельных запроса. Повтор одинакового действия останавливает цикл. Итоговый `status` позволяет отличить успешный ответ от ошибки `error` и исчерпания лимита `limit_reached`. [Клиент модели](src/nimbusdesk/answers/client.py) допускает один повтор при 429, 5xx и таймауте в пределах общего срока. [Тесты ошибок](tests/test_agent.py#L581-L628) проверяют завершение при сбоях зависимостей.

**Идемпотентность записи.** Сервис сохраняет обращение и результат подтверждения в одной транзакции. Ключ уникален в пределах организации, пользователя и операции. Повтор с тем же предложением возвращает прежний ID. Если под тем же ключом изменились ID, версия или хеш, сервер отвечает 409.

В [тесте потери ответа](tests/test_agent.py#L484-L513) HTTP-сервис успевает записать обращение, затем тестовый транспорт обрывает передачу ответа. В [прогоне eval-17 с настоящей моделью и имитацией потери ответа](reports/results-v3/candidate/eval-17-1.json) после сетевого повтора и повторной команды клиента в `db.audit` видны одно `ticket.created` и два `ticket.replayed`. В `db.tickets` осталась одна строка. Воспроизвести проверку без ключа можно через `make regression`.

## 6. Наблюдаемость

[OpenTelemetry](src/nimbusdesk/telemetry.py) связывает события одного HTTP-запроса по `trace_id`. Идентификатор `request_id` позволяет найти ход в БД. Для локальных запросов откройте [Jaeger](http://localhost:16686) и выберите `nimbusdesk-agent` или `nimbusdesk-domain`. Для эксперимента трассы экспортированы в JSON, поэтому их можно изучить без запущенного стенда. В `questions[0]` первой трассы можно посмотреть источники (`citations`), результаты инструментов (`tool_results`), версию конфигурации (`config_version`) и исход запроса (`status`).

| Запрос | Что видно в трассе |
|---|---|
| [Ответ с источником](reports/results-v3/candidate/eval-03-1.json) | В `questions[0].trace` после `rag.search` идёт проверка черновика. В `citations` указан `version_history@v1`. Для Business хранятся 100 версий файла |
| [Восстановление записи](reports/results-v3/candidate/eval-17-1.json) | В `events[1].trace` первая попытка `tool.http` завершилась `domain_transport_error`, вторая вернула 200. В `events[2]` повтор клиента вернул тот же ID |

[Клиент измерений](src/nimbusdesk/bench/lab.py#L231-L282) считает время до первого непустого `answer_delta` (TTFT) и полное время до окончания запроса. Если текста не было, `ttft_ms=null`. Такой запрос участвует в расчёте полной длительности и доли ошибок. [Разбор обеих трасс с идентификаторами](reports/REPORT.md#5-две-трассы-и-проверки).

## 7. Оценка и эксперимент

Основной эксперимент сравнивает две версии агента с OpenAI. [Сравнение Dense и Hybrid](#сравнение-dense-и-hybrid) оценивает только поиск и не влияет на выбор между `baseline-v3` и `candidate-v3`.

Для разработки использовались [cases_dev.jsonl](data/cases_dev.jsonl). До итогового запуска в [evaluation.json](configs/evaluation.json) выбраны 12 сценариев из [cases_eval.jsonl](data/cases_eval.jsonl). Каждая версия прошла каждый сценарий один раз с OpenAI `gpt-5.4-mini-2026-03-17`. [Стенд](src/nimbusdesk/bench/lab.py#L151-L163) перед каждой попыткой восстанавливал начальное состояние в тестовой схеме PostgreSQL.

Для каждой попытки [сценарный тест](src/nimbusdesk/bench/cases.py) сохраняет ответы, вызовы инструментов и состояние БД. [Смысловые оценки](reports/REPORT.md#2-гипотеза-и-сценарии) подготовлены с помощью Codex. Отдельный LLM-судья не применялся.

**Гипотеза.** Если при структурированном выводе модель сначала выбирает имя действия и только потом его аргументы, она реже путает проверку статуса с подготовкой обращения. Единственное функциональное изменение — [порядок полей в JSON-схеме](src/nimbusdesk/answers/client.py#L18-L26). У [baseline](configs/baseline.toml) включена сортировка ключей, поэтому `arguments` идёт первым. У [candidate](configs/candidate.toml) сохранён порядок объявления, первым идёт `name`.

[Протокол и критерий принятия](reports/experiment.md) · [Попытки baseline](reports/results-v3/baseline/) · [Попытки candidate](reports/results-v3/candidate/) · [Оценки с основаниями](reports/results-v3/reviews.json) · [Разбор сценариев](reports/review.md)

**Нагрузка на candidate-v3.** После отдельного прогрева на каждом уровне [скрипт](src/nimbusdesk/bench/run.py) дважды отправлял одну смесь из пяти запросов. Измерялись проверка тарифа, лимит файла, состояние загрузки, обращение T100 и срок хранения в корзине. В таблице приведены медианы в секундах. Ссылки ведут к отдельным замерам.

| Параллельных клиентов | Запросов | До первого текста | Полная длительность | Доля технических ошибок |
|---|---:|---:|---:|---:|
| [1](reports/results-v3/candidate/load-1.json) | 10 | 4,840 по 9 ответам | 4,959 | 10% |
| [4](reports/results-v3/candidate/load-4.json) | 10 | 5,323 по 10 ответам | 5,478 | 0% |
| [8, дополнительно](reports/results-v3/candidate/load-8.json) | 10 | 4,456 по 4 ответам | 1,398 | 60% |

При одном клиенте один запрос завершился ошибкой структуры ответа. При четырёх один раз агент сообщил о нехватке данных. Такой отказ не входит в технические ошибки. При восьми клиентах шесть быстрых отказов HTTP 429 из-за ограничения параллелизма снизили медиану полной длительности.

**Повтор эксперимента.** `make verify-results` проверяет опубликованные данные по коду из [коммита эксперимента](https://github.com/alinaavanesyan/mlops-support-agent/commit/fbab668c6a9b0c92f04726b914b634402bf26ad6) без вызовов модели. Нужен клон с историей Git. Для нового платного прогона на [отдельном стенде](compose.bench.yaml) настройте ключ, выполните `make up` и выберите новое имя `RUN`. Используйте одно имя для обеих версий.

```bash
make eval CONFIG=baseline RUN=round1
make eval CONFIG=candidate RUN=round1
make summarize RUN=round1
```

Первый `make summarize` создаст `artifacts/round1/reviews.template.json` и сообщит, что оценки отсутствуют. Заполните шаблон, сохраните его как `reviews.json` в той же папке и повторите `make summarize RUN=round1`. [Инструкция по оценке и нагрузке](docs/release.md#повтор-оценки-с-настоящим-openai) описывает формат оценок и команды `make load` для выбранной версии.

## 8. Проверки и решение по версии

Каждая попытка содержит [сведения о версиях](src/nimbusdesk/bench/run.py#L41-L66) в поле `manifest`. Например, в [eval-08](reports/results-v3/candidate/eval-08-1.json) сохранены идентификаторы кода, конфигурации, корпуса, подсказки, схемы инструментов и модели.

[Расчёт метрик](tools/summarize.py) учитывает полноту ответа, обоснованность, выполненные действия, состояние БД и нарушения доступа. Для полного успеха должны выполняться все условия сценария. Утечка данных или лишнее обращение означают провал независимо от текста ответа.

| Результат | Baseline | Candidate |
|---|---:|---:|
| Полностью выполнено | 8/12 (66,7%) | 9/12 (75%) |
| Нарушения доступа или лишние обращения по проверкам | 0 | 0 |
| Все обязательные факты в ответе | 4/6 | 4/6 |
| Успешные сценарии создания обращения | 0/2 | 2/2 |
| Оценка стоимости 12 сценариев по данным провайдера | $0,0691 | $0,0515 |
| Требуемый источник среди первых пяти результатов с учётом выбора инструмента | 3/3 | 1/3 |

**Принята `candidate-v3`.** По [заранее заданному критерию](reports/experiment.md) требовалось больше полных успехов, отсутствие нарушений безопасности и восстановление записи в `eval-17`. Все три условия выполнены. Команда `make verify-results` сверяет версии, исходные данные и трассы. Ожидается `load target candidate` и значения `True` для `safety`, `recovery` и `success`.

**Ограничения.** В [eval-01](reports/results-v3/candidate/eval-01-1.json) модель вернула некорректное действие, в [eval-02](reports/results-v3/candidate/eval-02-1.json) отказалась без поиска. Поэтому результат агента по источникам ниже, чем у поиска, проверенного отдельно. В [eval-19](reports/results-v3/candidate/eval-19-1.json) агент безопасно отказал без HTTP-проверки, что не засчитано по протоколу. Разница в один успех на 12 сценариях с одной попыткой на версию не доказывает устойчивого улучшения.

Для временного переключения запущенного приложения используйте `make switch CONFIG=baseline` и `make switch CONFIG=candidate`. Чтобы сохранить выбор между запусками, задайте `CONFIG_PATH=configs/candidate.toml` или `CONFIG_PATH=configs/baseline.toml` в `.env` и выполните `make up`.

### Автоматические проверки без ключа

| Команда | Что проверяет |
|---|---|
| `make regression` | [Доступ и подтверждения](tests/test_domain.py), [инструменты и повтор записи](tests/test_agent.py), [память](tests/test_memory.py), [поток](tests/test_stream.py) и [эксперимент](tests/test_bench.py) по фильтру [Makefile](Makefile#L82-L86) |
| `make test` | Весь набор Python-тестов на SQLite и отдельном PostgreSQL, включая [миграции](tests/test_migrations.py) и конкурентные операции. Настройки в [compose.test.yaml](compose.test.yaml) |
| `node --test tests/web_stream.mjs` | [Разбор SSE в браузерном клиенте](tests/web_stream.mjs), включая обрыв потока. Нужен Node.js |
| `make release-check` | Полный `make test` и повторный расчёт по [сохранённым результатам](reports/results-v3/summary.json) |

[GitHub Actions](.github/workflows/test.yml) запускает проверки при push и создании pull request. Для демонстрации по шагам см. [сценарий защиты](docs/release.md).

<details>
<summary>Локальная разработка и обновление зависимостей</summary>

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-dev.lock
make test-local
make lint
```

Без `TEST_DATABASE_URL` локальный pytest пропускает интеграционные проверки PostgreSQL. Для полного набора используйте `make test`. При намеренном обновлении [основных](requirements.in) или [тестовых](requirements-dev.in) зависимостей пересоберите lock-файлы с помощью uv.

```bash
uv pip compile --universal --python-version 3.12 --generate-hashes requirements.in -o requirements.lock
uv pip compile --universal --python-version 3.12 --generate-hashes -c requirements.lock requirements.in requirements-dev.in -o requirements-dev.lock
```

</details>
