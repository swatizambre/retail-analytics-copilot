FROM python:3.12-slim
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir . && useradd app
USER app
EXPOSE 8000
CMD ["uvicorn", "retail_copilot.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
