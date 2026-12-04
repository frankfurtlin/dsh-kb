"""Wiki 的统一异常类型。

单独一层：`generate`、`parse`、`lifecycle` 都要用它，放在任何一个业务模块里都会造成循环导入。
"""


class WikiError(RuntimeError):
    """Wiki 生成/回滚失败时抛出；路由层转成 400。"""
