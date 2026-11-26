# 事件契约注册中心的可组合版本与发布凭据

定义以 owner/name/rev 为身份。refs 的每项是 owner、name 与闭区间 lo/hi。kind 为 record 或 enum，record 的字段带 id/type/required，enum 的 symbols 为合法值集合。签发凭据 grant 固定完整定义组合。 字段 type 可为 int、str、bool 或 owner/name。记录可嵌套，JSON 对象的字段编号表示为字符串。

## 输入消息

每个 JSONL 文件是一段独立输入记录。每行包括整数秒点 at、消息名称 kind 与对象 record。at 代表中间件收到消息的时刻，同一秒内按行序提交。业务时间和对应回执引用写在 record 中。

- **definition**　owner/name/rev/kind/refs，以及 fields 或 symbols。
- **protect**　subject 保护此前已签发且可读的 grant。
- **propose**　尝试为 subject 的 root（owner/name/rev 三元组）申请 grant，有 until。
- **publish**　subject/pos 使用已签发 grant 登记一条历史事件，含 body。 body 必须可由该凭据对应的已解析定义解释。
- **cancel**　暂停 grant 的后续发布。
- **forget**　subject/through 确认这段位置无需再保留历史定义。
- **remove**　尝试删除 owner/name/rev；hard 表示上游已经丢失。
- **inspect**　查询 grant 或 subject 的历史位置。
- **restart**　注册服务重启。

## 示例

- shared-definition-upgrade-vs-compatibility.jsonl
- dependency-diamond-and-historical-pin.jsonl

## 读取演练资料

运行环境为 Python 3.11，只使用标准库。在根目录运行以下命令可核对文件格式及读取接口。

    python3 scenario_reader.py examples
    python3 -m unittest discover -v

资料读取器会按文件统计各类参与方消息的数量。演练记录只描述各参与方交给系统的输入。
