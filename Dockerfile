# The online demo (Railway): the whole system on one recorded fire video.
# A server on the internet has no camera. Real cameras need FireGuard on a computer at the site.
FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 OMP_NUM_THREADS=2 MALLOC_ARENA_MAX=2 YOLO_CONFIG_DIR=/tmp

# PyTorch without GPU parts: a much smaller image.
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN python scripts/get_weights.py && (python scripts/get_test_videos.py; test -f videos/fire/town_hall_fire.webm)

# Keys and the password come only from the variables of the service, never from this image.
CMD ["sh", "-c", "FIREGUARD_HOST=0.0.0.0 FIREGUARD_PORT=${PORT:-8000} exec python run.py --demo videos/fire/town_hall_fire.webm"]
