.PHONY: demo test build-frontend
demo:  ## 一条命令启动 Web 界面（http://127.0.0.1:8765/，前端构建产物已随仓库分发）
	python3 -m ontology_os serve
test:  ## 跑全部测试（标准库 unittest，零依赖）
	python3 -m unittest discover -s tests -v
build-frontend:  ## 重新构建 React 前端到 ontology_os/static（需要 Node ≥ 18）
	cd frontend && npm install --no-audit --no-fund && NODE_OPTIONS=--max-old-space-size=768 npm run build
