FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1 \
    RESEARCHMATE_HOME=/app
EXPOSE 8501
# GEMINI_API_KEY is passed at runtime (docker run -e GEMINI_API_KEY=...), never baked into the image.
CMD ["sh", "-c", "streamlit run src/app.py --server.port=${PORT:-8501} --server.address=0.0.0.0"]
