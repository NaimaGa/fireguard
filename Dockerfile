# The online demo (Render or Railway): the whole system on one recorded fire video, in 512 MB.
# A server on the internet has no camera. Real cameras need FireGuard on a computer at the site.
FROM python:3.12-slim-bookworm
WORKDIR /srv
# The clock in messages: East Africa, 3 hours before UTC in the POSIX way of writing.
ENV TZ=EAT-3 PYTHONUNBUFFERED=1 MALLOC_ARENA_MAX=2 OMP_NUM_THREADS=1 OPENCV_FOR_THREADS_NUM=1 FIREGUARD_DETECTOR=light FIREGUARD_DEMO_REPLAY=1

COPY deploy/requirements.txt deploy/requirements.txt
RUN pip install --no-cache-dir -r deploy/requirements.txt
COPY . .

# Keys and the password come only from the variables of the service, never from this image.
CMD ["sh", "-c", "FIREGUARD_HOST=0.0.0.0 FIREGUARD_PORT=${PORT:-8000} exec python run.py --demo deploy/town_hall_fire.mp4"]
