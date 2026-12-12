# Прямой доступ к LLM из Docker

Приложение обращается к `LLM_BASE_URL` самостоятельно из контейнера через httpx.
Диагностический `.tools/openai_smoke_macos.py` для обычного запуска не используется.

## Причина сбоя на текущей машине

Системный split-DNS macOS для `openai.com` направляет запросы в корпоративный
резолвер `127.0.0.1:253`, который возвращает только AAAA. Исходная сеть Colima
`user-v2` не имела IPv6-маршрута, а её DNS возвращал пустой ответ AAAA. Дополнительно
сертификат HTTPS-шлюза подписан доверенным в macOS `YandexInternalCA`, которого
нет в стандартном контейнерном trust store.

Эти параметры относятся к текущей корпоративной сети. Их не нужно копировать
на другой компьютер без проверки `scutil --dns` и корпоративных настроек.

## Настройка Colima

У профиля `nimbusdesk-hw3` включена shared-сеть socket_vmnet:

```bash
colima stop --profile nimbusdesk-hw3
colima start --profile nimbusdesk-hw3 --network-address --network-mode shared --activate=false
```

Colima добавляет интерфейс `col0` с IPv6 SLAAC и NAT66. Для работы socket_vmnet
нужна штатная установка Colima и соответствующие права; на этой машине они уже
были настроены. Docker volumes при перезапуске сохраняются.

В `~/.colima/nimbusdesk-hw3/colima.yaml` добавлен идемпотентный system provision:

```yaml
provision:
  - mode: system
    script: |
      #!/bin/sh
      set -eu
      printf '%s\n' 'server=/openai.com/192.168.5.2#253' > /etc/dnsmasq.d/nimbus-openai.conf
      systemctl restart dnsmasq
      printf '%s\n' 'net.ipv6.conf.col0.accept_ra=2' > /etc/sysctl.d/90-nimbus-ipv6.conf
      sysctl -p /etc/sysctl.d/90-nimbus-ipv6.conf
```

`192.168.5.2` — шлюз к macOS в текущей сети Colima, а порт 253 — уже работающий
корпоративный DNS. Это перенос существующей split-DNS настройки, без публичного
DNS, закреплённых адресов OpenAI или нового прокси. `accept_ra=2` сохраняет получение
маршрута через router advertisements, когда Docker включает IPv6 forwarding.
Глобальные настройки других профилей Lima не изменяются.

## Доверенные сертификаты приложения

В `.tools/certs/llm-ca.pem` локально экспортированы только публичные сертификаты
`YandexInternalRootCA` и `YandexInternalCA` из доверенного System Keychain. Закрытые
ключи не нужны. При ротации CA обновите этот файл из доверенного корпоративного
источника и пересоздайте `app`.

Локальный, исключённый из Git `compose.override.yaml`:

```yaml
services:
  app:
    volumes:
      - type: bind
        source: ./.tools/certs
        target: /etc/nimbusdesk/certs
        read_only: true
```

Настройки в `.env`:

```dotenv
LLM_CA_BUNDLE=/etc/nimbusdesk/certs/llm-ca.pem
NIMBUS_NETWORK_IPV6=true
```

Compose автоматически подхватывает `compose.override.yaml`. При явном списке
`-f` файлов включите его в этот список. CA не включён в Docker image. Проверка TLS
включена, дополнительное доверие применяется только к клиенту LLM.

## Проверка

Сначала проверьте DNS, IPv6 и HTTPS **без ключа** из `app`:

```bash
docker compose exec -T app python - <<'PY'
import socket
import httpx
from nimbusdesk.answers.client import ChatClient
from nimbusdesk.settings import Settings

s = Settings.from_env()
c = ChatClient(s, s.configuration()['generation'])
print(socket.getaddrinfo('api.openai.com', 443, socket.AF_INET6))
r = httpx.get('https://api.openai.com/v1/models', verify=c.tls_context,
              trust_env=False, follow_redirects=False, timeout=10)
print(r.status_code)  # 401: TLS и соединение работают; ключ намеренно не передавался.
PY
```

После успешной сетевой проверки запустите `make answer-smoke` — это платные
вызовы выбранной модели. Полные результаты сохраняются в `artifacts/answer-smoke.json`.
Для текущего локального Docker-профиля вместо `docker compose` доступен
`.tools/compose`; сама команда `make answer-smoke` использует HTTP на localhost.

## Возврат к обычной сети

Если корпоративный шлюз больше не используется, очистите `LLM_CA_BUNDLE`, удалите
локальное CA-монтирование и правило `nimbus-openai.conf` вместе с соответствующим
provision. Для отключения IPv6 задайте `NIMBUS_NETWORK_IPV6=false` и пересоздайте
сеть Compose без удаления volumes. Не отключайте проверку TLS для устранения
ошибок сертификатов. Исходная конфигурация текущей VM сохранена локально в
`artifacts/docker-network-backup/`.

Документация: [сети Lima и DNS](https://lima-vm.io/docs/config/network/user/),
[socket_vmnet](https://lima-vm.io/docs/config/network/vmnet/).
