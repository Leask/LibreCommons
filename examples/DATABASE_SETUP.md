# PostgreSQL 數據庫連接配置

## 概述

`api_server` 容器需要連接到 host 系統上的 PostgreSQL 數據庫。配置使用 `host.docker.internal` 來訪問 host 網絡。

## 環境變量配置

在 `.env` 文件中添加以下配置：

```bash
# PostgreSQL 連接配置
# 選擇以下其中一種方式：

# 方式1：使用 host.docker.internal（推薦）
POSTGRES_HOST=host.docker.internal
POSTGRES_PORT=5432
# 可選：逗號分隔的節點列表（host[:port]），第一個節點為主庫
# POSTGRES_NODES=10.0.0.10:5432,10.0.0.11:5432

# 方式2：使用 host 的實際 IP 地址
# POSTGRES_HOST=192.168.1.100
# POSTGRES_PORT=5432

# 方式3：使用 host 網絡模式（僅限 Linux）
# POSTGRES_HOST=127.0.0.1
# POSTGRES_PORT=5432

POSTGRES_DB=your_database_name
POSTGRES_USER=your_username
POSTGRES_PASSWORD=your_password

# 其他環境變量
HF_TOKEN=your_huggingface_token
```

## 配置說明

### 1. 網絡配置選項

#### 方式1：host.docker.internal（推薦）
- 適用於：Docker Desktop (Windows/macOS) 和 Linux
- 配置：`POSTGRES_HOST=host.docker.internal`
- 優點：跨平台兼容性好，自動解析

#### 方式2：使用 host 的實際 IP 地址
- 適用於：所有 Docker 環境
- 配置：`POSTGRES_HOST=192.168.1.100`（替換為實際 IP）
- 優點：直接明確，不依賴特殊主機名
- 獲取 IP：`ip addr show` 或 `ifconfig`

#### 方式3：使用 host 網絡模式（僅限 Linux）
- 適用於：Linux Docker
- 配置：`POSTGRES_HOST=127.0.0.1`
- 注意：需要將容器網絡模式改為 `network_mode: host`
- 優點：性能最好，直接使用 host 網絡

### 2. 環境變量
- `POSTGRES_HOST`: 數據庫主機（固定為 host.docker.internal）
- `POSTGRES_PORT`: PostgreSQL 端口（默認 5432）
- `POSTGRES_NODES`: （可選）配置多個節點以支持讀寫分離，第一個節點用於所有寫入
- `POSTGRES_DB`: 數據庫名稱
- `POSTGRES_USER`: 數據庫用戶名
- `POSTGRES_PASSWORD`: 數據庫密碼

## 使用方法

1. **創建 .env 文件**：
```bash
cp .env.example .env
# 編輯 .env 文件，填入實際的數據庫信息
```

2. **啟動服務**：
```bash
docker-compose up -d
```

3. **檢查連接**：
```bash
docker-compose logs api_server
```

## 注意事項

- 確保 host 上的 PostgreSQL 服務正在運行
- 確保 PostgreSQL 配置允許外部連接
- 檢查防火牆設置
- 如果使用 Docker Desktop，`host.docker.internal` 會自動解析
- 在 Linux 上，`extra_hosts` 配置確保了正確的網絡解析

## 故障排除

如果連接失敗，檢查：
1. PostgreSQL 服務狀態
2. 網絡配置
3. 環境變量是否正確設置
4. 防火牆規則
