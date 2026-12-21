# Python worker: часть курсовой по БД

Python получает команды `START`/`CANCEL` из Kafka, строит road/rail графы, сохраняет состояние своей задачи и события в PostgreSQL и публикует результаты. Для SQL используется Psycopg 3 и пул соединений; схема `worker` принадлежит Python.

- [Подготовка схемы и запуск](deployment.md)
- [Транзакции](transactions.md)
- [Тесты и фикстуры](testing.md)
- [Скрипт запуска общего стека](../deploy.py)

Общее ТЗ, ER-диаграмма и user stories лежат [на уровень выше](../README.md).
