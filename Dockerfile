FROM python:3.12-slim
WORKDIR /app
COPY . /app
ENV HOST=0.0.0.0 PORT=8765 ONTOLOGY_OS_DB=/data/ontology.db
VOLUME ["/data"]
EXPOSE 8765
# 非回环监听必须配 ONTOLOGY_OS_TOKEN 或 ONTOLOGY_OS_TOKENS，否则拒绝启动
CMD ["python3", "-m", "ontology_os", "serve"]
