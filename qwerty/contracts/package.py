"""识别 Python 源码所属包，为 M3 副本加载提供统一的导入根与模块名。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

__all__ = ["PackageContext", "package_context"]


@dataclass(frozen=True)
class PackageContext:
    """一个包内模块的加载上下文。

    ``import_root`` 是应加入 ``sys.path`` 的目录，``module_name`` 是传给
    ``importlib`` 的完整点分模块名；``top_package`` 用于复制整个顶层包，
    保证相对导入与包内绝对导入均可解析。
    """

    import_root: Path
    top_package: str
    module_name: str


def package_context(source_path: str | os.PathLike[str]) -> PackageContext | None:
    """若文件位于常规包内则返回加载上下文，否则返回 ``None``。

    通过父目录是否存在 ``__init__.py`` 判断包链；普通顶层模块与命名空间包
    不强行猜测模块名。``pkg/__init__.py`` 映射为模块 ``pkg``，
    ``src/pkg/sub/mod.py`` 映射为 ``pkg.sub.mod`` 且导入根为 ``src``。
    """
    path = Path(source_path).resolve()
    parent = path.parent
    package_parts: list[str] = []
    while (parent / "__init__.py").is_file():
        package_parts.insert(0, parent.name)
        parent = parent.parent
    if not package_parts:
        return None
    for part in package_parts:
        if not part.isidentifier():
            return None
    if path.name == "__init__.py":
        module_parts = package_parts
    else:
        if not path.stem.isidentifier():
            return None
        module_parts = package_parts + [path.stem]
    return PackageContext(
        import_root=parent,
        top_package=package_parts[0],
        module_name=".".join(module_parts),
    )
