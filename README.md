> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 净水站滤芯替代检索

净水站维护员在系统中处理混写滤芯材质、级别和槽位的换芯领料请求。发布带泵房范围的物料别名。改写后保留原铭牌字符区间，替代只走同接口且耐介质目录。系统给出按接口和介质核验后的滤芯领料凭条。

## 启动

```sh
docker compose up -d --build
docker compose exec -T app brackish status
docker compose exec -T app brackish demo
docker compose exec -T app pytest -q
```

本机接口 [API 文档](http://localhost:18200/docs)。服务使用一个本地 SQLite 数据库，Docker 卷 `desk-state` 保存发布和业务回执。`demo` 使用临时库执行开库、提交、变更、复查和切换五步，打印 JSON。演示数据的业务时钟为 2030 年 6 月 5 日。

## 操作

```sh
docker compose exec -T app brackish pick --from sample_data/first-cartridge-request.json --groups cartridge-desk
docker compose exec -T app brackish history
docker compose exec -T app brackish publish --from sample_data/cartridge-change-notice.json
docker compose exec -T app brackish switch --generation 1 --cursor 2
```

`publish` 接受 `--from -` 读取标准输入。退出码 2 表示业务字段无法验证，3 表示游标或幂等标记冲突，4 表示输入文件或状态库不可用。JSON 回执的主列表为 `pickable_cartridges`。在已有数据的库中发布时，应先读取 `status` 并更新变更单里的 `expected_cursor`。

本地 Python 3.12 也可直接运行 `pip install -r requirements.txt`、`pip install --no-deps -e .`、`brackish seed` 和 `brackish demo`。默认数据库路径 `state/brackish.sqlite`，可用环境变量 `APP_DB` 或 CLI `--db` 指定。

## HTTP 入口

`POST /cartridge/pick` 接收查询。读取当期回执用 `GET /cartridge/receipts/{identity}?scope=delta-intake`。写操作 `POST /cartridge/publications` 和 `POST /cartridge/edition-switch` 需要值班凭据。设置 `.env` 的 `APP_OPERATOR_TOKEN` 及授权组 `APP_OPERATOR_GROUPS` 后重建服务，传 `Authorization: Bearer <值班凭据>`。预览样例所需业务授权组为 `cartridge-desk`。

匿名查询使用 `public` 主体，只读取公开资料。`APP_READERS_JSON` 可配置令牌到 `subject` 和 `groups` 的映射。权限由服务端映射解析。值班端可固定 `at` 回放业务，普通查询由服务端取当前时间。本地 CLI 由持有数据库文件权限的操作者使用。
