"""Настройки gunicorn для веб-контейнера (Dockerfile → CMD ... -c deploy/gunicorn.conf.py).

Число процессов и потоков меняется без пересборки образа: впишите в deploy/.env.prod

    WEB_CONCURRENCY=6       # процессов
    GUNICORN_THREADS=4      # потоков в каждом

и пересоздайте контейнер: ``docker compose up -d --no-deps web`` (около 10 секунд сайт не отвечает).

Почему по умолчанию 6 процессов × 4 потока. У mimi 8 ядер (16 потоков), и на нём ещё пять сайтов, их базы,
туннели и конвейер новостей (он идёт внутри этого же контейнера через ``docker compose exec``). Python держит
одно ядро на процесс, поэтому 6 процессов под пиковой нагрузкой займут не больше 6 ядер, а два ядра
останутся Postgres, соседям и конвейеру. Память: процесс сайта под нагрузкой — до 150 МБ, шесть — меньше
1 ГБ из 14 ГБ свободных. Соединения с базой постоянные (CONN_MAX_AGE=600), у каждого потока своё: 6 × 4 = 24
из 100, которые разрешает Postgres (max_connections), плюс конвейер и команды по расписанию.
Если поднимаете WEB_CONCURRENCY × GUNICORN_THREADS выше 60, сначала поднимите max_connections.
"""
import os

bind = os.environ.get("GUNICORN_BIND", "0.0.0.0:8000")
workers = int(os.environ.get("WEB_CONCURRENCY", "6"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = 60
# Процесс перезапускается после ~1000 запросов: если где-то течёт память, она не копится неделями.
max_requests = 1000
max_requests_jitter = 100
# Файл-пульс процессов — в памяти, а не на диске контейнера (иначе gunicorn может счесть живой
# процесс зависшим при медленном диске). На Маке /dev/shm нет — там gunicorn берёт временную папку.
worker_tmp_dir = "/dev/shm" if os.path.isdir("/dev/shm") else None
