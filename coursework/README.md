# Курсовая работа: базы данных транспортного аналитического сервиса

Общее ТЗ: [requirements.xml](requirements.xml) и [requirements.dtd](requirements.dtd). Статус — **проект для согласования**: подтверждение преподавателя нужно получить отдельно. Проверка структуры: `sh coursework/validate.sh` из корня репозитория.

| Требование | Материал |
| --- | --- |
| Общее ТЗ в XML/DTD | [requirements.xml](requirements.xml), [requirements.dtd](requirements.dtd) |
| ER-диаграммы двух схем и user stories | [model.md](model.md), [user-stories.md](user-stories.md) |
| Развёртывание, начальные данные | [deployment.md](deployment.md), [общий скрипт](deploy.py), [Go](go/deployment.md), [Python](python/deployment.md) |
| Тесты и тестовые данные | [Go](go/testing.md), [Python](python/testing.md) |
| UI и API | [usage.md](usage.md), [OpenAPI](../backend/api/openapi.yaml) |
| Транзакции | [Go](go/transactions.md), [Python](python/transactions.md) |

Схема `public` принадлежит Go orchestrator, схема `worker` — Python worker. Между схемами нет внешних ключей; связь проходит через Kafka и общий `job_id`. Подробности и указатели на код находятся в папках [go](go/README.md) и [python](python/README.md).
