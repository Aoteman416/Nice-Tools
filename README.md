# Nice-Tools

[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows-0078D4?logo=windows&logoColor=white)](https://www.microsoft.com/)

个人实用小工具合集，每个工具放在独立子目录中，各自带说明文档。

## 工具列表

| 工具 | 目录 | 说明 |
| --- | --- | --- |
| 白夜电竞每日自动抽奖 | [`baiyeqiandao/`](./baiyeqiandao/) | 每天 12:00 自动抽奖，token 自动续期，结果记入日志 |

## 目录结构

```text
Nice-Tools/
├── README.md          # 本索引
├── .gitignore         # 忽略敏感凭据与运行产物
└── baiyeqiandao/      # 每日自动抽奖工具
    ├── README.md
    ├── auto_draw.py
    └── install_task.ps1
```

## 新增工具

在此仓库根目录新建子目录，放入脚本与 `README.md`，然后更新本索引的工具列表即可：

```bash
git add -A && git commit -m "新增工具：xxx" && git push
```

> 请勿提交包含 token、账号密码、个人信息的配置文件；`.gitignore` 已排除常见敏感文件。
