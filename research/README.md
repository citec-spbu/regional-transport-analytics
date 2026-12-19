# Research — Исследование транспортно-логистических графов

В данном разделе представлены исследовательские Jupyter-ноутбуки, посвящённые построению и анализу автомобильных и железнодорожных графов.

## Исследовательские ноутбуки

| Ноутбук | Описание |
|---|---|
| [transport_logistics_graph_research.ipynb](notebooks/transport_logistics_graph_research.ipynb) | Исследование графовых моделей транспортно-логистической системы, возможностей OSMnx и NetworkX, построение и визуализация маршрутов. |
| [warehouse_selection_f.ipynb](notebooks/warehouse_selection_f.ipynb) | Отбор складов из OpenStreetMap, привязка к дорожной сети и построение кратчайших маршрутов. |
| [road_graph_metrics_research.ipynb](notebooks/road_graph_metrics_research.ipynb) | Исследование метрик автомобильного графа: транспортная доступность складов, PageRank, Betweenness Centrality и доля складских маршрутов. |
| [rail_graph_research.ipynb](notebooks/rail_graph_research.ipynb) | Исследование железнодорожной инфраструктуры, отбор объектов OSM, построение топологии, сжатие графа и расчёт метрик. |
| [rail_graph_validation.ipynb](notebooks/rail_graph_validation.ipynb) | Проверка железнодорожной маршрутизации на реальных данных, исследование точек подключения станций и влияния границ области анализа. |

## Данные и результаты

- [notebooks/data/rail/](notebooks/data/rail/) — исходные данные железнодорожных исследований.
- [results/rail/infrastructure/](results/rail/infrastructure/) — результаты исследования железнодорожного графа.
- [results/rail/validation/](results/rail/validation/) — результаты проверки железнодорожных маршрутов.

Инструкция по запуску железнодорожных исследований приведена в [README_RAIL.md](notebooks/README_RAIL.md).

## Используемые инструменты

- Python
- OSMnx
- NetworkX
- SciPy
- GeoPandas
- Shapely
- Jupyter Notebook

## Документация

Описание графовых моделей, алгоритмов, метрик и принятых решений представлено в [GitHub Wiki проекта](https://github.com/Arseny-P/regional-transport-analytics/wiki).

Исследовательские ноутбуки используются для проверки алгоритмов и обоснования решений, применяемых при разработке сервиса.
