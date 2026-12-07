# 用 Docker Compose 运行 Airflow 巡检练习

从 Airflow 页面手动触发一次诊断，通过任务日志获得诊断编号，然后回到现有工作台查看报告。练习使用 2026-12-02 的演示数据。Airflow 先读取发布批次，再提交带批次的巡检请求。支持每日定时巡检和手动触发，可用同一批次重复触发验证去重。

## 准备环境

通过 Docker 官方文档安装并打开 Docker Desktop。采用 Windows 的 WSL2 后端，使用 Linux 容器。在 PowerShell 确认两条命令能返回版本，再进入目录。 [Docker Desktop 安装](https://docs.docker.com/desktop/setup/install/windows-install/)

~~~powershell
docker version
docker compose version
Set-Location 'D:\MyPython_code\data-quality-agent\orchestration\airflow'
~~~

Agent 的 FastAPI 在 Windows 上运行。可先打开 http://127.0.0.1:8001/workspace 验证。Docker 里的 Airflow 默认通过 `host.docker.internal:8001` 访问宿主机上的 Agent。Airflow 使用单独的 PostgreSQL 保存任务记录，连接名为 `metadata-db`。 [Docker Desktop 容器网络](https://docs.docker.com/desktop/features/networking/)

## 第一次启动

只在首次配置时创建 `.env`。它保存此练习的数据库密码和 Airflow 内部签名密钥。

~~~powershell
if (-not (Test-Path -LiteralPath '.env')) {
    $airflowDbPassword = [guid]::NewGuid().ToString('N')
    $airflowJwtSecret = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    Get-Content -LiteralPath '.env.example' |
        ForEach-Object {
            $line = $_ -replace '^AIRFLOW_DB_PASSWORD=$', "AIRFLOW_DB_PASSWORD=$airflowDbPassword"
            $line -replace '^AIRFLOW_JWT_SECRET=$', "AIRFLOW_JWT_SECRET=$airflowJwtSecret"
        } | Set-Content -LiteralPath '.env' -Encoding ascii
}
docker compose config --quiet
docker compose up -d
docker compose ps
docker compose logs --tail 80 airflow
~~~

- `config --quiet` 检查 Compose 文件和变量，输出发生的错误。
- `up -d` 下载镜像并启动容器。`ps` 查看容器状态。`logs` 查看启动过程。
- Compose 把你在 D 盘的 `dags/` 文件夹挂载到容器内的 `/opt/airflow/dags`。编辑本地 DAG 后，Airflow 会重新读取。
- 看到 `Airflow is ready` 后访问 http://127.0.0.1:8087。默认用户名为 `admin`，Airflow 会生成密码。可以在本机运行下一条命令查看密码文件。 [Airflow 本地启动说明](https://airflow.apache.org/docs/apache-airflow/stable/start.html)

~~~powershell
docker compose exec airflow cat /opt/airflow/simple_auth_manager_passwords.json.generated
~~~

## 从容器调用诊断 API

先从容器内部测试 HTTP 连通性。执行成功会输出诊断 API 的 HTTP 200。

~~~powershell
docker compose exec airflow python -c "import os, urllib.request; base = os.environ['DQ_AGENT_API_BASE_URL'].rstrip('/'); print(urllib.request.urlopen(base + '/openapi.json', timeout=5).status)"
~~~

1. 在 Airflow 页面找到 `dau_report_inspection`，启用 DAG，然后点 **Trigger**。
2. 保留演示日期 `2026-12-02` 并确认。在 `start_diagnosis` 任务的日志中找到 `run_id`。
3. 将编号填到 `http://127.0.0.1:8001/workspace?run_id=编号`。预期报告为前七天均值 100 人，当天 60 人，确认清洗误过滤 Mobile 40 人。

如果容器内的连通性检查失败，先在 Windows 确认工作台和诊断 API 已启动。若诊断 API 使用不同端口，修改 `.env` 的 `DQ_AGENT_API_BASE_URL` 后重新执行 `docker compose up -d`。同一统计日和发布批次共用一份巡检报告。两次触发的任务日志会显示同一个编号。同日发布新批次时，会生成新的巡检报告。

## 每日定时巡检

DAG 在每天 UTC 00:05（北京时间 08:05）检查前一个 UTC 自然日的日报。比如 12 月 3 日 UTC 00:05 会检查统计日 12 月 2 日的日报。调度延迟时，仍用原来的计划触发时间计算目标日期。手动触发时，可以在表单指定待查日期。

当前演示数据的最后一个统计日是 2026-12-02。自动巡检查到没有日报的日期会记录缺报。Airflow 容器和诊断 API 运行时，可在 Airflow 页面查看下一次计划执行时间。

## 停止练习

~~~powershell
docker compose down
~~~

容器停止后，命名卷继续保存 Airflow 的任务历史和日志。下一次执行 `docker compose up -d` 会继续使用这些数据。
