"""启动前只检查配置是否可用，不打印密码或访问模型接口。"""

from rag.env import get_env


def main() -> None:
    password = get_env("APP_PASSWORD")
    admin = get_env("ADMIN_PASSWORD")
    if get_env("ALLOW_LOCAL_DEMO", "0") != "0":
        raise SystemExit("请设置 ALLOW_LOCAL_DEMO=0")
    if password in ("", "change-me"):
        raise SystemExit("请设置独立的 APP_PASSWORD")
    if admin and admin in (password, "change-me"):
        raise SystemExit("请设置独立的 ADMIN_PASSWORD 或留空关闭管理员入口")
    print("访问配置检查通过。")


if __name__ == "__main__":
    main()
