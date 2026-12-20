"""Stream one pinned object into an exclusive installer cache. No model loading."""  # 传输层只把一个对象放进独占缓存，成功的依据是完整文件的长度和摘要。

import hashlib  # 同时支持整文件哈希与前缀增量哈希。
import json  # 记录可复核的断点元数据。
import os  # 通过文件描述符复核打开后的对象。
import re  # 限定校验标签和清单摘要的字符范围。
import stat  # 只允许普通文件接收下载内容。
from http.client import HTTPException  # 捕获读取响应时的协议错误。
from urllib.error import HTTPError  # 把 HTTP 错误状态与传输异常分开处理。
from urllib.parse import urlsplit  # 将主机与路径、查询参数分开检查。
from urllib.request import HTTPRedirectHandler, Request, build_opener  # 控制重定向目标及请求头的传递范围。


_CHUNK = 2 ** 20  # 每次至多读 1 MiB，大文件不整体进内存。
_HOSTS = {  # 限定每个传输起点的跳转范围，是否允许取件由上层安装器决定。
    "github.com": {"github.com", "objects.githubusercontent.com",  # GitHub 的初始请求也可转向对象存储。
                   "release-assets.githubusercontent.com", "github-releases.githubusercontent.com"},  # 覆盖两种发行附件托管地址。
    "huggingface.co": {"huggingface.co", "cdn-lfs.huggingface.co", "cdn-lfs.hf.co",  # 保留通用传输层的 HF 跳转限制，本版安装器不会为 HF 生成下载请求。
                       "cdn-lfs-us-1.hf.co", "cdn-lfs-eu-1.hf.co", "cas-bridge.xethub.hf.co"},  # 纳入区域存储和桥接服务的确切主机名。
}  # 两个起点分别限定可用的目标主机。


# 用途　提取传输地址中的 HTTPS 主机
# 参数　url 为起始地址或重定向地址字符串
# 返回与影响　返回主机名，拒绝不符合格式的地址
# 上下游　fetch、_open 或 redirect_request → _host → 主机名单检查
# 例子与预期　_host('https://github.com/a') 得到 github.com，http 地址抛出 ValueError。
def _host(url):  # 起始和跳转地址共用同一组格式约束。
    parsed = urlsplit(url)  # 把地址拆成协议、网络位置、路径等字段。
    if parsed.scheme != "https" or parsed.netloc != parsed.hostname or "\\" in url:  # 要求网络位置仅有主机，拒绝附带账号、端口或反斜杠的地址。
        raise ValueError("Expected an HTTPS distribution URL")  # 用固定错误提示避免输出原始地址。
    return parsed.hostname  # 调用者还要核对主机是否在本次允许范围内。


class _Redirect(HTTPRedirectHandler):  # 给标准重定向处理器加上分发来源边界。
    # 用途　保存起始主机对应的跳转范围
    # 参数　self 为跳转处理器，origin 为已核实的起始主机名
    # 返回与影响　初始化实例，记录允许的主机集合
    # 上下游　_open → _Redirect → redirect_request
    # 例子与预期　_Redirect('github.com').allowed 包含 release-assets.githubusercontent.com。
    def __init__(self, origin):  # 一个起点只选自己对应的主机集合。
        self.allowed = _HOSTS[origin]  # 一次下载内的后续跳转沿用同一范围。

    # 用途　检查服务器建议的下一跳地址
    # 参数　self 为处理器，req 为原请求，fp 为响应流，code、msg、headers 为响应状态及头，newurl 为跳转地址
    # 返回与影响　合格时返回标准库的重定向结果，越界时抛出 ValueError
    # 上下游　HTTP 响应 → redirect_request → 标准库构造后续请求
    # 例子与预期　GitHub 请求若转到 https://example.org/a，在访问该地址前拒绝。
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # 参数保持与标准库回调一致。
        if _host(newurl) not in self.allowed:  # 对每一跳重新核对协议及精确主机名。
            raise ValueError("Unapproved distribution host")  # 拦住超出该来源许可名单的跳转。
        return super().redirect_request(req, fp, code, msg, headers, newurl)  # 交给标准库继续处理状态、方法和可转发请求头。


# 用途　按起始主机限制跳转，安装流程只请求 RF 附件
# 参数　url 为固定对象地址，headers 为本次 GET 的请求头字典
# 返回与影响　返回可关闭的响应或 HTTPError 对象，可能产生网络流量
# 上下游　_download → _open → 状态与区间核验
# 例子与预期　模拟服务返回 403 时，调用者能读到响应状态 403，不将响应正文写进缓存。
def _open(url, headers):  # 传输逻辑只在这里发出请求。
    origin = _host(url)  # 核实起始主机，当前安装器只会传入 RF 的 GitHub 附件地址。
    request = Request(url, headers=headers)  # 接收上层决定的区间和编码要求。
    if origin == "huggingface.co" and (token := os.environ.get("HF_TOKEN")):  # 仅 HF 起点能读取环境中的访问值，RF 的请求不会进入此分支。
        request.add_unredirected_header("Authorization", f"Bearer {token}")  # 凭据仅用于原请求，不随重定向转发。
    try:  # 使正常响应与 HTTP 状态错误有统一的关闭方式。
        return build_opener(_Redirect(origin)).open(request, timeout=60)  # 套用当前起点的跳转限制，阻塞操作超时值为 60 秒。
    except HTTPError as error:  # 例如服务端用 416 表示请求区间无效。
        return error  # inspect only status, then close like a normal response  # 将异常当作响应交给上层按状态分流。


class _StatusError(OSError):  # 让上层单独识别可安全展示的状态错误。
    """Only numeric HTTP status, without the signed URL or server message."""  # 错误说明只用状态及固定提示，不回显签名链接。


# 用途　检查缓存文件类型和字节数
# 参数　path 为缓存目标、残件或断点记录的 Path
# 返回与影响　返回字节数，缺失为 None，链接或特殊对象会报错
# 上下游　fetch、_checkpoint、_receive → _size → 决定复用或重取
# 例子与预期　空文件得到 0，路径不存在得到 None，符号链接得到 ValueError。
def _size(path):  # 检查结果区分缺失与零长度。
    try:  # 只将确实缺失的文件视为尚未创建。
        info = path.lstat()  # 读取最后一个路径分量本身的信息，不跟随符号链接。
    except FileNotFoundError:  # 首次安装可能没有任何已有缓存。
        return None  # 保留缺失状态，避免和空文件混淆。
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:  # 仅接受链接计数为 1 的普通文件。
        raise ValueError("Unsafe cache entry")  # 防止缓存中的其他对象被读取或替换。
    return info.st_size  # 返回统计时的字节长度供后续比较。


# 用途　按已核实的偏移打开私有缓存写入流
# 参数　path 为受控缓存文件路径，offset 为要保留的前缀长度，默认 0
# 返回与影响　返回定位后的二进制流，失败时关闭文件并抛错
# 上下游　_receive → _writer → 写入数据或断点元数据
# 例子与预期　原有 8 字节且 offset=8 时从第 9 字节写入；传入 7 会因长度变化被拒绝。
def _writer(path, offset=0):  # 数据文件可追加，断点记录默认从头改写。
    # 网络等待期间文件可能变化，截断前再次检查已打开的文件描述符。
    flags = os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW  # 写入时允许新建，不跟随末级链接，避免阻塞在管道等对象上。
    stream = os.fdopen(os.open(path, flags, 0o600), "wb")  # 新建时仅给所有者读写权限，用二进制流包装已打开的描述符。
    try:  # 流已建立，后续检查出错要释放它。
        info = os.fstat(stream.fileno())  # 对打开的对象再查一次，防止只依赖请求前的路径检查。
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:  # 打开之后仍须是无其他硬链接的普通文件。
            raise ValueError("Unsafe cache entry")  # 在修改文件内容前拒绝异常对象。
        if offset and info.st_size != offset:  # 只有已有长度与非零断点精确一致才继续追加。
            raise ValueError("Cache length changed")  # 长度变化意味着准备续写的偏移已失效。
        stream.truncate(offset)  # 从头传输时清空旧内容，续传时保留已核前缀。
        stream.seek(offset)  # 把写指针移到下一个待写字节。
        return stream  # 由调用方的 with 在写完后关闭流。
    except BaseException:  # 包括中断在内的异常都需要释放句柄。
        stream.close()  # 关闭尚未交给调用者的流。
        raise  # 保留原错误供上层决定是否可重试。


# 用途　计算现有文件的 SHA-256 上下文
# 参数　path 为待核的缓存文件或部分文件路径
# 返回与影响　返回可继续 update 的哈希对象
# 上下游　_checkpoint 或 fetch → _digest → 前缀续算或完整性比较
# 例子与预期　内容为字节串 abc 时，返回对象的十六进制摘要以 ba7816bf 开头。
def _digest(path):  # 既可核对完整对象，也可为续传恢复增量计算。
    with path.open("rb") as stream:  # 原始字节不经过文本解码或换行替换。
        return hashlib.file_digest(stream, "sha256")  # 标准库读完整个文件后返回哈希对象。


# 用途　筛选本工具接受的强 ETag 格式
# 参数　tag 为响应或本地断点中的 ETag 值
# 返回与影响　返回可作真值判断的匹配结果，非字符串返回 False
# 上下游　_checkpoint、_receive → _strong → 决定能否续传
# 例子与预期　带双引号的 "abc" 可用，带弱标记的 W/"abc" 不匹配。
def _strong(tag):  # 强标签用于向远端验证请求的仍是同一版本。
    return isinstance(tag, str) and re.fullmatch(r'"[!\x23-\x7e]{1,256}"', tag)  # 只取双引号内含 1 至 256 个所列可见字符的标签，排除弱标签。


# 用途　核对上次已保存的前缀能否继续使用
# 参数　part 为残件路径，state 为断点文件路径，identity 为请求摘要，size 为预期总字节数
# 返回与影响　返回下一偏移、强标签或 None、哈希上下文三元组
# 上下游　_download → _checkpoint → 构造 Range 和 If-Range 请求头
# 例子与预期　总长 100、残件 60 字节且记录全部一致时从 60 开始，前缀被改写则从 0 重取。
def _checkpoint(part, state, identity, size):  # 恢复前同时核本地残件和远端对象的关联。
    """A source, validator, byte offset and local prefix must all agree."""  # 仅长度相符不能排除同长损坏。
    length, metadata_size = _size(part), _size(state)  # 分别读取数据前缀和元数据的实际长度。
    if length and length < size and metadata_size and metadata_size <= 2048:  # 只解析未完成的非空前缀及不超过 2048 字节的非空记录。
        try:  # 记录可能因上次中断只写了一部分。
            data = json.loads(state.read_text(encoding="ascii"))  # 把本程序生成的 ASCII JSON 转回 Python 数据。
        except (ValueError, RecursionError):  # 无法解码或层次过深的记录都不能支撑续传。
            data = None  # 让损坏记录走从头下载分支。
        if (isinstance(data, dict) and data.get("identity") == identity  # 确认字典绑定相同来源、文件名、总长与目标摘要。
                and data.get("offset") == length and _strong(data.get("etag"))):  # 位置应与实际前缀一致，且标签可用于 If-Range。
            digest = _digest(part)  # 重读本地残件，恢复已经计算过的哈希进度。
            if data.get("prefix") == digest.hexdigest():  # 断点保存的摘要还要与当前文件内容相同。
                return length, data["etag"], digest  # 同时交付偏移、版本标签和后续要更新的哈希对象。
    return 0, None, hashlib.sha256()  # 任一条件不足便放弃旧偏移，准备从首字节重新计算。


# 用途　读取单一 HTTP 响应头并拒绝重复值
# 参数　response 为响应对象，name 为要检查的字段名
# 返回与影响　返回字段值或 None，重复头抛出 ValueError
# 上下游　_download、_receive → _header → 响应一致性检查
# 例子与预期　模拟响应包含两条 Content-Length，即使数值相同也拒绝。
def _header(response, name):  # 避免在多个冲突的响应头之间任意取值。
    if not hasattr(response.headers, "get_all"):  # 隔离测试可使用只支持单值的普通字典。
        return response.headers.get(name)  # 缺少字段时返回 None。
    values = response.headers.get_all(name, [])  # 标准响应中列出同一名称的全部值。
    if len(values) > 1:  # 声明多次时难以可靠确定该取哪个值。
        raise ValueError("Duplicate HTTP header")  # 停止使用这次响应。
    return values[0] if values else None  # 唯一值可用，未提供仍留空。


# 用途　校验响应头、分块接收并保存可用断点
# 参数　response 为响应流，part、state 为临时数据及断点路径，identity 为对象身份，size 为总长，offset 为写入位置，digest 为前缀哈希对象，metrics 为统计字典
# 返回与影响　写入残件并累计网络字节，长度异常抛错，尚未替换最终目标
# 上下游　_download → _receive → fetch 的整件校验
# 例子与预期　总长 100、已存 60 字节时还需 40 字节；只收到 30 字节会报告截断，有强标签时可保存 90 字节处的断点。
def _receive(response, part, state, identity, size, offset, digest, metrics):  # 网络流量和已存长度从不同的起点累加。
    tag = _header(response, "ETag")  # 读取后续可作为版本凭据的标签。
    length = _header(response, "Content-Length")  # 获取本次响应声明的字节数。
    if length is not None and length != str(size - offset):  # 续传时声明值必须对应剩余部分。
        raise ValueError("Unexpected HTTP length")  # 在打开写入流之前拦截长度冲突。
    if _header(response, "Content-Encoding") not in (None, "identity"):  # 拒绝压缩等会改变字节偏移含义的编码。
        raise ValueError("Unexpected HTTP encoding")  # 不尝试把编码后的长度换算成清单长度。
    if not offset and _size(state) is not None:  # 从头开始时先检查旧断点文件是否存在。
        state.unlink()  # 旧偏移不适用于即将写入的新前缀。
    with _writer(part, offset) as out:  # 从核准位置继续写入残件，或从头写入。
        while block := response.read(min(_CHUNK, size - offset + 1)):  # 至多读取一块，接近终点时多探一个字节以检出超长响应。
            metrics["network_bytes"] += len(block)  # 按本次实际收到的字节计量，含随后因错误被拒的块。
            offset += len(block)  # 数据位置在上次偏移基础上前进。
            if offset > size:  # 新块若使总长超过上限则不能写入。
                raise ValueError("Oversize response")  # 超长数据不进入临时文件。
            out.write(block)  # 将本次确认未超长的原始字节写入残件。
            digest.update(block)  # 哈希上下文按同一顺序吸收新数据。
            if offset < size and _strong(tag):  # 仅为未收完且具有强标签的数据记录续传位置。
                out.flush()  # 先把数据推出 Python 缓冲区，再更新断点。
                checkpoint = {"identity": identity, "etag": tag, "offset": offset,  # 把当前偏移绑定到此次对象身份和版本标签。
                              "prefix": digest.hexdigest()}  # 保存截至此处的摘要，重试时可检测同长改写。
                with _writer(state) as marker:  # 用完整的新记录替换旧断点内容。
                    marker.write(json.dumps(checkpoint).encode("ascii"))  # 保存 JSON 元数据，不写入下载地址或请求凭据。
    if offset != size:  # 响应已经读完，还须确认累计长度达标。
        raise OSError("Truncated download")  # 截断时保留残件供重跑核查。


# 用途　决定续传、整件重取或报告失败
# 参数　url 为对象地址，part、state 为残件和断点路径，identity 为请求摘要，size 为清单总长，metrics 为传输统计字典
# 返回与影响　按可验证的区间接收数据并更新网络字节数，有访问表时另记 RF 传输结果，失败上抛
# 上下游　fetch → _download → _receive
# 例子与预期　从 60 续传总长 100 的对象时，206 应返回 bytes 60-99/100；若起点为 61 则改为完整请求。
def _download(url, part, state, identity, size, metrics):  # 从本地证据和远端响应共同判断可用区间。
    offset, tag, digest = _checkpoint(part, state, identity, size)  # 或取得可信前缀，或得到零偏移与空哈希对象。
    while True:  # 允许区间不合格时回到请求起点一次。
        headers = {"Accept-Encoding": "identity"}  # 要求直接传输对象字节，便于对照大小与偏移。
        if offset:  # 只有非零断点才提出区间请求。
            headers.update({"Range": f"bytes={offset}-", "If-Range": tag})  # 从尚未写入的位置开始读取，并要求远端核对强标签。
        # 命中缓存会提前返回。这里记录网络访问结果，文件完整性另验。
        if "access" in metrics:  # 安装回执提供来源访问表，单独调用传输函数时也允许只统计字节。
            metrics["access"]["rf"] = "failed"  # 发起 RF 请求前先记为失败，连接或接收中断时不能误报成功。
        with _open(url, headers) as response:  # 每次尝试结束都关闭相应响应流。
            status = response.status  # 先判断返回整件、部分内容还是错误。
            if offset and status in (206, 412, 416):  # 分别处理分段响应、前提不满足和区间无效。
                if (status != 206 or _header(response, "ETag") != tag  # 续写要求服务端接受区间且版本标签一致。
                        or _header(response, "Content-Length") not in (None, str(size - offset))  # 如果声明内容长度，必须精确等于剩余字节数。
                        or _header(response, "Content-Range") != f"bytes {offset}-{size - 1}/{size}"):  # 响应区间必须从断点延续至最后一个字节，且总长匹配。
                    # 未确认前缀对应的区间时不追加，去掉 Range 后尝试一次完整请求。
                    offset, digest = 0, hashlib.sha256()  # 放弃旧前缀的累计值，下轮不再发区间请求。
                    continue  # 先关闭本次响应，避免混用两个对象的字节。
            elif status == 200 and _header(response, "Content-Range") is None:  # 服务端返回不含区间头的整件时直接使用该响应。
                offset, digest = 0, hashlib.sha256()  # 即使最初请求续传，也从零开始接收这份整件。
            else:  # 其余状态或头部组合不满足接收条件。
                raise _StatusError(f"HTTP {int(status)}; check source and access")  # 只传递状态码和固定排查方向，避免泄露签名地址。
            _receive(response, part, state, identity, size, offset, digest, metrics)  # 分块落盘，并把新增网络字节计入本次尝试。
            if "access" in metrics:  # 完整接收后才更新访问结果，命中本地缓存时不会走到这里。
                metrics["access"]["rf"] = "success"  # 只确认 RF 传输成功，内容是否可用还要看长度和 SHA-256。
            return  # 已完整接收，交给调用方核对清单摘要。


# 用途　按清单复用、恢复或获取单个完整对象
# 参数　url 为固定源地址，dest 为锁内缓存目标路径，expected 含 size_bytes 和 sha256，metrics 含 network_bytes 计数
# 返回与影响　成功返回 None，必要时将合格残件更名为目标；失败不把未核验内容交给调用者
# 上下游　model_install.download → fetch → 单文件复核或有序合并分卷
# 例子与预期　缓存与预期大小、摘要均相符时不产生网络流量；同长但内容不同的残件不能直接升为目标。
def fetch(url, dest, expected, metrics):  # 对整件和单个 RF 分卷采用相同的完整性规则。
    """Verify or fetch one file. The caller owns the locked cache directory."""  # 调用方持有缓存目录对应的锁，当前函数只处理一个文件。
    size, checksum = expected.get("size_bytes"), expected.get("sha256")  # 从已选条目取得目标字节数和预期摘要。
    if (type(size) is not int or size < 1 or not isinstance(checksum, str)  # 长度要求正整数，排除布尔值和空文件。
            or not re.fullmatch("[a-f0-9]{64}", checksum)):  # SHA-256 按固定 64 个小写十六进制字符表示。
        raise ValueError("Invalid object size or SHA-256")  # 缺少可信预期值时不发请求。
    if _host(url) not in _HOSTS or urlsplit(url).query or urlsplit(url).fragment:  # 初始地址必须属于固定来源，且不接受查询串或片段。
        raise ValueError("Unapproved object origin")  # 拒绝把临时跳转链接当成固定来源。
    if ".." in dest.parts or any(parent.is_symlink() for parent in dest.absolute().parents):  # 阻止通过上级路径或父级符号链接偏离指定缓存。
        raise ValueError("Unsafe cache path")  # 路径不安全时禁止访问目标文件。
    prior_size = _size(dest)  # 记下目标原有长度，稍后可识别部分并发变化。
    if prior_size == size and _digest(dest).hexdigest() == checksum:  # 同时核对长度和内容，只有完全一致才复用。
        return  # 已有合格文件，无须重新取件。
    part = dest.with_name(dest.name + ".part")  # 残件与正式缓存目标分开命名。
    state = dest.with_name(dest.name + ".part.json")  # 单独存放前缀摘要、偏移和强标签。
    _size(state)  # 若断点路径为链接等异常对象，立即停止。
    identity = hashlib.sha256(json.dumps([url, dest.name, size, checksum]).encode()).hexdigest()  # 绑定地址、目标名、总长和摘要，不同版本不得共享断点。
    try:  # 网络异常在此转换为便于排查的安全提示。
        if _size(part) != size or _digest(part).hexdigest() != checksum:  # 上次若在收齐后中断，完整且正确的残件可省去传输。
            _download(url, part, state, identity, size, metrics)  # 否则按断点证据选择续传或从头获取。
    except _StatusError:  # HTTP 状态错误已经过滤了原始地址。
        raise  # 原样上抛，让用户区分访问失败和传输损坏。
    except (OSError, ValueError, HTTPException):  # 合并处理本地读写、内容验证和 HTTP 协议异常。
        # 签名跳转地址、代理信息和请求头都不应写入回执。
        raise OSError("Transfer failed; check access, source and cache, then retry") from None  # 屏蔽可能含敏感参数的底层异常链。
    if _size(part) != size or _digest(part).hexdigest() != checksum:  # 在改名之前复核整个文件，包括此前已存在的字节。
        raise ValueError("Downloaded file failed SHA-256 verification")  # 摘要或长度不符时拒绝形成可用缓存。
    if _size(dest) != prior_size:  # 比较等待前后的目标长度，检测新建、消失或变长等变化。
        raise ValueError("Cache changed during transfer")  # 出现目标变化时留给调用方排查，不直接替换。
    state.unlink(missing_ok=True)  # 完整残件通过校验后，断点记录不再需要。
    part.replace(dest)  # 在同一目录内将核准的残件改为目标名称。
