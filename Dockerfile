FROM python:3.13-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY index.py .
RUN useradd --system phoenix && mkdir /data && chown phoenix /data && chmod 700 /data
USER phoenix
ENV PHOENIX_DATA=/data
CMD ["uvicorn", "index:app", "--host", "0.0.0.0", "--port", "8000"]
