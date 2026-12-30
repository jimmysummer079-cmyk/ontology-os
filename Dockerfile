FROM python:3.12-slim
WORKDIR /app
COPY . /app
# 非 root 运行：函数沙箱子进程与服务端同为低权限用户（方案 P1）。
# 已有 /data 卷若为 root 所有，升级时先 chown 10001:10001 再启动。
RUN useradd --uid 10001 --create-home ontology \
    && mkdir -p /data \
    && chown -R ontology:ontology /app /data
USER ontology
ENV HOST=0.0.0.0 PORT=8765 ONTOLOGY_OS_DB=/data/ontology.db
VOLUME ["/data"]
EXPOSE 8765
# 非回环监听必须配 ONTOLOGY_OS_TOKEN 或 ONTOLOGY_OS_TOKENS，否则拒绝启动
CMD ["python3", "-m", "ontology_os", "serve"]
