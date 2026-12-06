FROM python:3.12-alpine

WORKDIR /app
COPY rewriter.py .

ENV PORT=5680 \
    BIND=0.0.0.0 \
    CACHE_DIR=/cache \
    EXIT_URI="" \
    UPSTREAMS="{}"

EXPOSE 5680
CMD ["python", "rewriter.py"]
