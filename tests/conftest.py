"""测试用的数据库：默认每个用例一个干净的 SQLite 文件，表结构走真实的迁移脚本。

设了 COVHUB_TEST_DATABASE_URL 就改用那个库（MySQL / PostgreSQL），每个用例前
降到 base 再升到 head 清空 —— 跨库规则（String 长度、JSON 列默认值……）只有在真库上
跑过才算数。
"""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from covhub.db import engine, migrate

EXTERNAL = os.environ.get("COVHUB_TEST_DATABASE_URL")


@pytest.fixture(scope="session")
def jacoco_sample(tmp_path_factory):
    """干净检出时用随仓库提供的 JaCoCo 生成真实 exec 和 XML，测试间只读共享。"""
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("生成 JaCoCo 样本需要 JDK")
    lib = Path(__file__).resolve().parents[1] / "lib"
    root = tmp_path_factory.mktemp("jacoco")
    (root / "Probe.java").write_text(
        'package probe; public class Probe { public static void main(String[] args) {\n'
        '    if ("1".equals(args[0])) System.out.println("one");\n'
        '} }\n', encoding="ascii")
    subprocess.run(["javac", "-g", "-d", ".", "Probe.java"], cwd=root, check=True)
    execs = []
    for i in range(3):
        name = f"{i}.exec"
        subprocess.run(["java", f"-javaagent:{lib / 'jacocoagent.jar'}=destfile={name},sessionid=probe{i}",
                        "-cp", ".", "probe.Probe", str(i)], cwd=root, check=True)
        execs.append(name)
    subprocess.run(["java", "-jar", lib / "jacococli.jar", "report", *execs,
                    "--classfiles", "probe", "--xml", "jacoco.xml"], cwd=root, check=True)
    return root


@pytest.fixture
def db(tmp_path):
    if EXTERNAL:
        engine.dispose()
        migrate.downgrade(EXTERNAL, "base")
        migrate.upgrade(EXTERNAL)
        url = EXTERNAL
    else:
        url = "sqlite:///" + str(tmp_path / "t.db").replace("\\", "/")
        migrate.upgrade(url)
    engine.configure(url)
    yield url
    engine.dispose()


@pytest.fixture
def db_url_for_app(tmp_path):
    """给 TestClient 用：返回该写进配置文件的 URL（外部库先清空）。"""
    if EXTERNAL:
        # 降到 base 再升到 head 清空。app 里 prepare_database 每个进程只检查一次结构，
        # 所以这里必须自己升回 head，不能指望它
        engine.dispose()
        migrate.downgrade(EXTERNAL, "base")
        migrate.upgrade(EXTERNAL)
        return EXTERNAL
    return "sqlite:///" + str(tmp_path / "t.db").replace("\\", "/")
