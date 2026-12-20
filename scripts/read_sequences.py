"""Read FASTA or wrapped FASTQ and hash the original byte stream exactly once per pass."""  # 流式读取跨行记录，在每一遍读取时同步计算原始字节的摘要。

import gzip  # 压缩层只负责恢复记录流。
import hashlib  # 文件指纹需要跨多个缓冲区累计。
import io  # 把带摘要的原始流包装成可预读的缓冲流。
import zlib  # 捕获解压底层损坏。
from dataclasses import dataclass  # 用只读对象传递一条记录。
from pathlib import Path  # 取得原始文件的元数据。

from common import Error, digest, require  # 复用统一的异常类型与内容摘要。


@dataclass(frozen=True, slots=True)  # 限制字段并防止传给下游后意外改写。
class Record:  # 这里只表示原始记录，不表示切分后的计算单位。
    row_index: int  # 从零开始的位置在重名时仍唯一。
    record_id: str  # 标题第一个词，缺失时为空串。
    header: str  # 完整标题用来还原用户提供的说明。
    sequence: str | None  # 空串表示已知长度零，None 表示无法可靠解码。
    undecodable_digest: str | None = None  # 无法解码时仍能保留原始内容指纹。

    # 用途　区分正常文本与不可解码序列的指纹
    # 参数　self 为当前实例
    # 返回与影响　十六进制 SHA-256 文本
    # 上下游　Record 实例 → prepare、iter_units
    # 例子与预期　同一条 acgt 与 ACGT 经规范化后摘要相同。
    @property  # 让准备与重读阶段按同一方式取记录身份。
    def sha256(self):  # 区分正常文本与不可解码序列的指纹。
        return self.undecodable_digest or digest(self.sequence.encode("utf-8"))  # 已知异常优先取原字节摘要，否则使用规范化序列。


class HashedReader(io.RawIOBase):  # 在解压之前截取字节，保证 gzip 的指纹对应磁盘原件。
    # 用途　在原件和解压层间建立计量流
    # 参数　self 为当前实例，source 为原始来源
    # 返回与影响　初始化流状态，隐式返回 None
    # 上下游　iter_records 提供二进制 source → readinto
    # 例子与预期　新打开的文件尚未读入时 size 为 0。
    def __init__(self, source):  # 在原件和解压层间建立计量流。
        self.source = source  # 保留二进制流的读位置。
        self.hash = hashlib.sha256()  # 每次打开从新的哈希状态开始。
        self.size = 0  # 这里计原件字节，不能当作碱基数。

    # 用途　声明原始流可读
    # 参数　self 为当前实例
    # 返回与影响　布尔值 True
    # 上下游　io.BufferedReader 检查 → readinto
    # 例子与预期　构造缓冲流后能调用 peek，不会因不可读而中止。
    def readable(self):  # 声明原始流可读。
        return True  # 允许 BufferedReader 使用该对象。

    # 用途　更新实际消耗的字节数和指纹
    # 参数　self 为当前实例，buf 为可写缓冲
    # 返回与影响　实际填入字节数
    # 上下游　缓冲层给出可写 buf → meter.size 与 hash
    # 例子与预期　只剩 3 字节且给出 8 字节缓冲时返回 3，摘要只增加这 3 字节。
    def readinto(self, buf):  # 更新实际消耗的字节数和指纹。
        n = self.source.readinto(buf)  # n 只表示这一次实际填入的字节数。
        self.hash.update(memoryview(buf)[:n])  # 只摘要有效部分，末块没填满的尾部不能重复计入。
        self.size += n  # 累计值可用来判断是否读到了文件末尾。
        return n  # 上层按这个长度消费刚收到的内容。


# 用途　获取可复查的原件信息
# 参数　path 指向已存在且可取文件状态的原始 FASTA 或 FASTQ 文件，可用 gzip 压缩。先 stat，再用 is_file() 确认常规文件。code 默认 10，重读期间复核可传 20。此处不解析序列内容。
# 返回与影响　含 size 和 mtime_ns 的字典
# 上下游　预检与迁移定位 → 前后状态比对
# 例子与预期　不存在的路径默认抛出代码 10，读取中途再检查可指定 20。
def source_info(path, code=10):  # 获取可复查的原件信息。
    try:  # 将路径异常统一映射到调用者指定的阶段。
        st = Path(path).stat()  # 一次取得本次文件的大小与时间。
        require(Path(path).is_file(), f"Not a file: {path}", code)  # 目录也有大小，仍需核实常规文件资格。
        return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}  # 只保存两项轻量指标，内容身份另用完整摘要确定。
    except OSError as exc:  # 包括原件不存在或读取权限不足。
        raise Error(code, f"Cannot open input {path}: {exc}") from exc  # 保留原始错误链便于定位。


# 用途　移除记录内物理换行
# 参数　blob 为单行字节
# 返回与影响　去尾换行后的 bytes
# 上下游　parse → _record
# 例子与预期　传入带 CRLF 的两字节 AC，得到 b'AC'。
def _line(blob):  # 移除记录内物理换行。
    return blob.rstrip(b"\r\n")  # 不剔除空格或其他可疑字符，让准备阶段有机会识别。


# 用途　构造保留标题与原始顺序的记录
# 参数　i 为位置，head 为原始标题，body 为正文
# 返回与影响　Record 实例
# 上下游　parse 给出编号、标题字节与序列行 → Record
# 例子与预期　编号 0、标题 >x note、内容 ac 得到 ID x，序列 AC。
def _record(i, head, body):  # 构造保留标题与原始顺序的记录。
    title = _line(head)[1:].decode("utf-8")  # 去掉首字节标记，保留 ID 后面的描述。
    first = title.split(maxsplit=1)  # 最多拆成两段，纯空白标题得到空列表。
    raw = b"".join(body)  # 跨行序列在本记录内拼接。
    try:  # 尝试把碱基内容解释成文本。
        sequence = raw.decode("utf-8")  # 按字符计数之前必须解码成功。
    except UnicodeDecodeError:  # 边界仍然可靠，可把这条留在主表。
        # The boundary is known, but a byte count is not a reliable base count.
        return Record(i, first[0] if first else "", title, None, digest(raw))  # 长度未知时只传原始字节摘要。
    return Record(  # 标题丢失也要分配原始位置。
        i, first[0] if first else "", title, sequence.translate(str.maketrans("acgtn", "ACGTN"))  # 只转换五种小写碱基，非法内容不静默替换。
    )  # 把合法文本留给后续资格筛查。


# 用途　按记录边界逐条产出
# 参数　stream 为输入流
# 返回与影响　逐条 yield Record
# 上下游　已解压字节流 → iter_records
# 例子与预期　Q0.fastq 的折行不额外增加 row_index。
def parse(stream):  # 按记录边界逐条产出。
    head = stream.readline().removeprefix(b"\xef\xbb\xbf")  # 仅移除文件开头可能出现的 UTF-8 BOM。
    require(head, "empty_file", 10)  # 无首行就无法建立任何记录。
    require(head[:1] in (b">", b"@"), "missing_initial_header", 10)  # 依内容区分两种结构。
    index = 0  # 索引从首条记录的 0 开始。
    if head.startswith(b">"):  # FASTA 以每个新标题结束上一条。
        parts = []  # 只暂存当前记录的物理行。
        for line in stream:  # 流式消费后续字节行。
            if line.startswith(b">"):  # 尖括号只在行首作为分隔。
                yield _record(index, head, parts)  # 当前标题配上新标题之前的全部序列。
                head, parts = line, []  # 清空缓冲并保留刚读到的新标题。
                index += 1  # 下一条即使 ID 相同也独立编号。
            else:  # 非标题行属于当前记录。
                parts.append(_line(line))  # 逐行去掉换行后再拼接。
        yield _record(index, head, parts)  # 文件结束时补交最后一条，即使序列为空。
        return  # 防止继续走 FASTQ 分支。
    while head:  # 每轮从一条 FASTQ 标题开始。
        require(  # 读完上一条质量后应准确停在标题处。
            head.startswith(b"@"), f"quality_length_mismatch: next header after {index - 1}", 10  # 不能靠向后搜索 @ 猜下一个边界。
        )  # 结构错误停止整份文件。
        parts = []  # 重置本条序列片段。
        for line in stream:  # 序列允许跨越多行。
            if line.startswith(b"+"):  # 加号后面的注释不参与 ID 校验。
                break  # 切换到质量部分。
            require(not line.startswith(b"@"), f"missing_plus row={index}", 10)  # 分隔符前先遇到新标题说明结构缺损。
            parts.append(_line(line))  # 只累计序列本身。
        else:  # 循环正常耗尽意味着没遇到加号。
            raise Error(10, f"missing_plus row={index}")  # 带上当前行号便于定位坏记录。
        length = sum(map(len, parts))  # 质量部分须匹配拼接前各序列行的总字节数。
        count = 0  # 已接受的质量字节从零开始。
        # Even an empty record has one physical quality line. Quality content is opaque.
        while True:  # 空记录也要消耗一条质量行。
            line = stream.readline()  # 质量可以分行，首字符也可以是 @。
            require(line, f"quality_length_mismatch row={index}", 10)  # 过早结束说明质量不足。
            count += len(_line(line))  # 忽略行结束符，不限制质量字符。
            require(count <= length, f"quality_length_mismatch row={index}", 10)  # 一行跨过目标长度时无法再可靠拆分。
            if count == length:  # 精确达到目标才允许读取下一条标题。
                break  # 不再额外取一行质量。
        yield _record(index, head, parts)  # 结构通过才交给下游。
        head = stream.readline()  # 此时下一个物理行必须是标题或文件结束。
        index += 1  # 原始记录位置只加一次。


# 用途　一遍中同步读取及校验原件
# 参数　path 指向已存在、可按二进制读取的原始 FASTA 或 FASTQ 文件，支持 gzip。facts 是可选字典，读完才写入整份文件的摘要和计数。progress 可选，用于报告读取进度。
# 返回与影响　记录迭代器，耗尽后填充 facts
# 上下游　路径和可选事实字典、进度对象 → prepare 或 iter_units
# 例子与预期　完整读 Z.fasta 后 facts 的 records 为 2。
def iter_records(path, facts=None, progress=None):  # 一遍中同步读取及校验原件。
    path = Path(path)  # 统一字符串和路径对象两种输入。
    before = source_info(path)  # 记下本遍开始时的原件状态。
    facts = {} if facts is None else facts  # 调用者可传空字典，在完整迭代后读到事实。
    count = 0  # 记录数与计算单位数分开统计。
    try:  # 把压缩损坏和文本损坏分开诊断。
        with path.open("rb") as raw:  # 按二进制打开，避免换行转换破坏原件摘要。
            meter = HashedReader(raw)  # 把原件流交给计量器。
            buffered = io.BufferedReader(meter, 1024 * 1024)  # 用 1 MiB 缓冲支持按行读取。
            zipped = buffered.peek(2)[:2] == b"\x1f\x8b" or path.suffix.lower() == ".gz"  # 同时识别 gzip 魔数与扩展名，预读不会吞掉首行。
            stream = gzip.GzipFile(fileobj=buffered) if zipped else buffered  # 压缩文件在摘要层之后解压。
            with stream:  # 结束或异常时释放流。
                for record in parse(stream):  # 同一解析器消费两种来源。
                    count += 1  # 按解析成功的记录数累计。
                    if progress:  # 函数测试可以不提供监视器。
                        progress.tick(meter.size, f"records={count}")  # 进度以原件已读取字节为主，另报记录数。
                    yield record  # 上游按需取一条，避免整文件驻留。
            require(  # 只有完整消费生成器才执行末尾一致性检查。
                before == source_info(path, 20) and meter.size == before["size"],  # 指标应稳定且计量值应等于文件大小。
                "Input changed during read",  # 中途修改不能提交计划。
            )  # 不一致时沿用完整性错误码。
            facts.update(before, sha256=meter.hash.hexdigest(), records=count, gzip=zipped)  # 这一步才把可信摘要和记录总数交还调用者。
    except (gzip.BadGzipFile, EOFError, zlib.error) as exc:  # 截断、CRC 失败或底层格式异常统一处理。
        raise Error(10, "gzip_corrupt") from exc  # 无法保证后续边界，返回文件错误。
    except UnicodeError as exc:  # 标题解码问题不在可局部保留的序列字节分支。
        raise Error(10, "Input header/sequence must be UTF-8") from exc  # 给出编码要求并保留底层原因。


# 用途　预览记录身份和长度
# 参数　path 指向要预览或完整检查的可读 FASTA 或 FASTQ 原文件，支持 gzip。row_index 为零基原始位置，默认 None 表示完整读取。progress 为可选进度对象。
# 返回与影响　预览标志或文件级信息
# 上下游　step read → 终端与 cli 回执
# 例子与预期　row_index=1 成功时 preview 为 1，complete_check 为 False。
def inspect_input(path, row_index=None, progress=None):  # 预览记录身份和长度。
    facts = {}  # 完整预览时接收最终的文件级事实。
    if progress:  # 允许脱离终端直接检查记录。
        progress.begin("read", source_info(path)["size"])  # 分母是原件字节数。
    for rec in iter_records(path, facts, progress):  # 每次只拿一条原始记录。
        if row_index is None or rec.row_index == row_index:  # 未指定位置表示全部预览。
            print(  # 终端预览不创建运行目录。
                rec.row_index,  # 显示零起始原始位置。
                repr(rec.header),  # 让制表符等不可见字符以可辨形式出现。
                len(rec.sequence) if rec.sequence is not None else "NA",  # 无法解码的长度不能写成零。
                rec.sha256,  # 用这一列核对规范化后的序列身份。
                sep="\t",  # 四项用制表符隔开。
            )  # 不打印完整序列和质量行。
            if row_index is not None:  # 指定行号时提前结束。
                return {"preview": row_index, "complete_check": False}  # 只看一条不能宣称全文件通过。
    require(row_index is None, "row-index outside input", 10)  # 完整读完仍未命中即越界。
    return facts  # 全文件预览才报告原始字节摘要。
