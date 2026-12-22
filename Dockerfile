# Reproducible runtime for pdf2epub.
#   docker build -t pdf2epub .
#   docker run --rm -v "$PWD:/work" -w /work pdf2epub convert book.pdf -o out/book.epub -p manning
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY pdf2epub ./pdf2epub
COPY profiles ./profiles

ENTRYPOINT ["python", "-m", "pdf2epub"]
CMD ["--help"]
