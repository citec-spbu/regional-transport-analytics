# Go orchestrator: часть курсовой по БД

Go принимает HTTP-запросы от интерфейса, хранит регионы и пользовательские задачи в PostgreSQL, отправляет команды Python worker через Kafka и сохраняет пришедшие результаты. Драйвер доступа — `pgx/v5`, миграции — Goose. Таблицы Go находятся в схеме `public`.

- [Развёртывание, схема и начальные данные](deployment.md)
- [Транзакции и точки показа кода](transactions.md)
- [Тесты и тестовые данные](testing.md)
- API: [`backend/api/openapi.yaml`](../../backend/api/openapi.yaml)

Общее ТЗ, ER-диаграмма и user stories лежат [на уровень выше](../README.md).
