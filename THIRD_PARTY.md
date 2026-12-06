# Происхождение кода и сторонние компоненты

## Основа проекта

В документах предыдущей итерации зафиксирован выбор `contradictionchecker` как основы:
[коммит 0004311d81e9eb852ea096e73a19ef2bd03d7521](https://github.com/toddaerickson/contradictionchecker/tree/0004311d81e9eb852ea096e73a19ef2bd03d7521),
лицензия Apache-2.0. Исходный текст лицензии сохранён без изменений в
[docs/licenses/contradictionchecker-LICENSE](docs/licenses/contradictionchecker-LICENSE).
Автор репозитория — GitHub `toddaerickson`; это атрибуция источника, а не утверждение об авторстве нашего кода.

После выбора основы команда переработала приложение: текущий конвейер находится в `app/`,
интерфейс — в `static/`. Прежний каталог `upstream/` и его окружение в сдачу не включены.
История выбора и исходные проверки: [comparison.md](docs/comparison.md), [baseline.md](docs/baseline.md).
Эти ссылки описывают происхождение решения; они не являются построчным аудитом заимствований.

Для сравнения изучался [Coherence, коммит 7d3d81f6a31258879ebc9fa9e6d0ad71523d6775](https://github.com/kashu23/coherence/tree/7d3d81f6a31258879ebc9fa9e6d0ad71523d6775),
MIT. Его ядро не является зависимостью `app/`. Исходная лицензия сохранена в
[docs/licenses/coherence-LICENSE](docs/licenses/coherence-LICENSE).

Обе лицензии получены из указанных коммитов 6 декабря 2026 года. Их сохранение
не назначает общую лицензию собственному коду команды и не меняет авторских уведомлений.

## Зависимости

Точные версии находятся в [uv.lock](uv.lock). Машинный перечень установленных пакетов,
заявленных лицензий, адресов проектов и SHA-256 текстов:
[manifest.json](docs/licenses/dependencies/manifest.json).
Рядом лежат тексты LICENSE, NOTICE и уведомления, поставляемые самими дистрибутивами.
Перечень получен на чистом окружении `uv sync --locked`, а не из общего окружения разработчика.

Основные лицензии: FastAPI, Pydantic, python-docx, openpyxl и pymorphy3 — MIT;
Uvicorn, pypdf и HTTPX — BSD-3-Clause; Anthropic SDK и python-multipart — Apache-2.0;
Pillow — MIT-CMU. Среди транзитивных зависимостей certifi использует MPL-2.0.
Для PDFium учитываются дополнительные уведомления, поставляемые с pypdfium2;
общая подпись лицензии Python-обёртки не заменяет эти уведомления.

Повторить проверку после изменения зависимостей:

```sh
uv sync --locked
uv run --locked python scripts/license_inventory.py --out docs/licenses/dependencies
```

Пакеты для другой платформы, отсутствующие в проверенном окружении, перечислены
в `not_installed`. Для распространения отдельной сборки Windows перечень нужно
сформировать и на Windows. Это ограничение явно сохраняется в отчёте.

## Данные

Лицензии программных библиотек не распространяются автоматически на документы корпуса.
Источники, номера, даты получения, текстовые копии и ограничения OCR:
[data/open/SOURCES.md](data/open/SOURCES.md),
[data/english/easa/sources.json](data/english/easa/sources.json).
Учебные документы помечены `created_for_testing: true` и не выдаются за официальные нормативы.
