# Stock Doc has no dependencies, so the base image is the whole build.
FROM python:3.12-slim
WORKDIR /app
COPY stockdoc.py index.html ./
ENV HOST=0.0.0.0 PORT=8777
EXPOSE 8777
CMD ["python", "stockdoc.py", "--serve"]
