# 网吧空调控制中心

`system/server` 现在是一个完全自包含的服务端，只负责两件事：

- 主动探测电脑在线状态
- 根据区域在线人数，通过内置的米家云客户端控制空调

它不依赖 Home Assistant，也不依赖外部 Python 项目目录。

## 架构

```text
PC Prober -> StateManager -> AutomationEngine -> ACManager -> Xiaomi Cloud -> AC devices
```

核心模块：

- `server/app/pc_prober.py`
  - 多信号探测电脑在线状态
- `server/app/state.py`
  - 维护电脑、区域、空调的实时状态
- `server/app/automation.py`
  - 区域第一台上线开空调，最后一台离线延时关空调
- `server/app/ac_controller.py`
  - 统一的空调控制抽象
  - 当前后端为 `mijia_cloud`
- `server/app/mijia_cloud_api.py`
  - 内置的米家云登录态、签名和属性读写实现
- `server/app/mijia_client.py`
  - 对米家云 API 的线程安全封装
- `server/app/mijia_poller.py`
  - 周期性回读米家云端空调状态
- `server/app/api.py`
  - REST API 和前端 WebSocket
  - 包含米家登录管理端点：`/api/mijia/status`、`/api/mijia/login/start`、`/api/mijia/login/poll`、`/api/mijia/logout`

## 运行前准备

### 1. Python

需要 Python 3.11 或更高版本。

### 2. 米家登录

首次启动**不需要**预先登录。服务启动后即可访问 Web 界面，PC 探测、区域和电脑管理等功能都能正常工作；空调控制相关调用在未登录时会在日志里提示 `auth file not found`，但不会阻塞服务运行。

登录态保存路径：

```text
system/server/data/mijia/auth.json
```

默认配置在 `server/config/server.yaml`：

```yaml
mijia:
  auth_path: data/mijia/auth.json
  spec_cache_dir: data/mijia/spec_cache
  poll_interval_seconds: 30
```

#### 方式一：Web 扫码登录（推荐）

1. 启动服务后，打开 `http://<server-ip>:8080`
2. 顶栏切到 **系统设置** tab
3. 左侧"米家账号"卡片点击 **扫码登录**（已登录时按钮文字为"重新登录"，会直接覆盖旧登录态）
4. 右侧出现二维码，使用米家 App → 我的 → 扫一扫，并在手机上确认登录
5. 扫码成功后状态自动刷新为"已登录"，登录态写入 `auth.json`

二维码 120 秒内有效。同一时间只允许一个扫码会话；过期或失败后再次点击会发起新会话。

页面也提供 **退出登录** 按钮：删除 `auth.json` 并清空内存中的客户端缓存。

#### 方式二：命令行扫码登录（备用）

如果服务还没启动或不方便访问 Web，可使用本仓库自带脚本完成首次登录：

```powershell
cd system\server
python tools\mijia_login.py
```

脚本会在终端打印二维码，扫码成功后写入同一份 `auth.json`。

### 3. 电脑和空调配置

需要填写：

- `server/config/pcs.yaml`
- `server/config/areas.yaml`
- `server/config/acs.yaml`

#### `pcs.yaml`

每台电脑都必须配置稳定 IP，服务端依赖它做主动探测。

#### `acs.yaml`

每台空调需要配置：

- `did`
- `model`
- `mapping`

示例：

```yaml
acs:
  - ac_id: EAST_AC_1
    area_code: EAST
    name: 东区空调 1
    enabled: true
    controller:
      type: mijia_cloud
      did: "1234567890123456789"
      model: "xiaomi.aircondition.xxx"
      mapping:
        power:
          kind: property
          siid: 2
          piid: 1
          on_value: true
          off_value: false
        mode:
          kind: property
          siid: 2
          piid: 2
          values:
            auto: 1
            cool: 2
            heat: 3
            dry: 4
            fan_only: 5
        temperature:
          kind: property
          siid: 2
          piid: 3
```

## 启动

进入 `system/server` 后运行：

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

默认地址：

```text
http://localhost:8080
```

## 工作流程

1. `pc_prober.py` 周期性探测电脑在线状态
2. `state.py` 更新区域在线人数
3. `automation.py` 根据人数变化决定开关空调
4. `ac_controller.py` 通过内置米家云客户端调云端接口
5. `mijia_poller.py` 定时回读空调状态
6. 前端通过 `/ws` 实时看到区域状态、空调状态和日志

## 现阶段限制

- 不同空调型号的 `siid/piid` 可能不同，`acs.yaml` 里的 `mapping` 需要按实际设备填写
- 空调状态回读目前是轮询，不是事件订阅
