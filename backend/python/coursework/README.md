# Комплект для защиты проекта по базам данных

Статус ТЗ: **проект для согласования**. Преподаватель должен подтвердить его отдельно; отметка в файле не заменяет согласование.

| Требование | Материал |
| --- | --- |
| ТЗ и XML/DTD | [requirements.xml](requirements.xml), [requirements.dtd](requirements.dtd); проверка `sh validate.sh` |
| Аналитика, ER и user stories | [model.md](model.md), [user-stories.md](user-stories.md) |
| Развёртывание и начальные данные | [deployment.md](deployment.md), `compose.yaml`, `compose.worker-storage.yaml`, [deploy.py](deploy.py) |
| Тесты и тестовые данные | [testing.md](testing.md), `backend/python/tests`, `backend/orchestrator-service/testdata/spb.geojson` |
| UI и API | [usage.md](usage.md), `backend/api/openapi.yaml` |
| Транзакции | [transactions.md](transactions.md) |

Описание относится к состоянию кода на 21.12.2026. Схемы Go и Python имеют разных владельцев в одной PostgreSQL базе. Между их таблицами нет внешних ключей: связность межсервисного обмена обеспечивается контрактом Kafka и идентификаторами задачи.
