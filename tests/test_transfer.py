"""Exercise the installer transfer path using only synthetic bytes and loopback."""  # 用合成字节和本机回环服务验证续传，不读取实际模型。

import hashlib  # 用完整样本计算期望 SHA-256。
import os  # 构造共享同一文件内容的硬链接。
import sys  # 将本工程的 tools 加入本次测试的模块搜索路径。
import threading  # 在后台线程接收前台发出的测试请求。
from http.client import HTTPConnection  # 从本机端口读取真实 HTTP 响应。
from http.server import BaseHTTPRequestHandler, HTTPServer  # 用最小处理器控制状态码、响应头和返回内容。
from pathlib import Path  # 根据测试文件而非命令启动目录定位项目。
from types import SimpleNamespace  # 用属性把响应设置和可观测的传输结果组织在一起。
from urllib.request import Request  # 在内存中构造用于检查重定向规则的请求。

import pytest  # 提供临时目录、补丁、参数组合和预期异常断言。

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))  # 优先从当前工程根加载被测工具。
import transfer  # 测试正式传输逻辑，仅替换其对外连接。


_URL = "https://github.com/example/fixture/releases/download/1/unit"  # 用示例发行地址表示第一种来源身份，请求将被转到回环服务。
_HUB = "https://huggingface.co/example/fixture/resolve/1/unit"  # 第二种地址用来检测来源变化和授权头范围。
_DATA = bytes(range(256)) * 64  # 0 至 255 的字节序列重复 64 次，共 16,384 字节。
_SPEC = {"size_bytes": len(_DATA), "sha256": hashlib.sha256(_DATA).hexdigest()}  # 用原始完整材料固定大小与摘要，损坏响应不会改变期望。
_CUT = 3865  # 在第 3,865 字节后切断，特意避开 1,024 字节的块边界。


# 用途　建立只监听本机的独立传输练习场景
# 参数　tmp_path 为测试临时目录，monkeypatch 用于还原请求函数和块大小
# 返回与影响　产生一个可配置的 job，结束时停止回环服务
# 上下游　pytest → server → 下载用例 → 资源回收
# 例子与预期　首次调用 server.run() 在 3,865 字节处中断，完整对象期望长度为 16,384 字节。
@pytest.fixture  # 为每次参数化测试创建独立的本机服务。
def server(tmp_path, monkeypatch):  # 把临时磁盘、可配置响应与请求轨迹交给用例。
    job = SimpleNamespace(requests=[], fault="cut", etag='"original"',  # 初始模拟强 ETag 下的中途断流，requests 依次保存请求条件。
                          dest=tmp_path / "unit", part=tmp_path / "unit.part",  # 分离完整目标与可恢复的前缀，便于核查是否提前替换。
                          state=tmp_path / "unit.part.json",  # 独立存放偏移、来源身份和前缀摘要。
                          metrics={"network_bytes": 0, "copied_bytes": 0})  # 区分网络接收字节与离线复制量。

    class Handler(BaseHTTPRequestHandler):  # 用当前测试的 job 决定每次请求得到的响应。
        # 用途　关闭回环处理器的默认访问日志
        # 参数　self 为本次请求处理器，args 为日志模板及其参数
        # 返回与影响　返回 None，不输出访问日志
        # 上下游　HTTP 处理器的日志调用 → log_message → 用例另查 job.requests
        # 例子与预期　响应 403 时日志方法保持静默，状态码仍传回客户端。
        def log_message(self, *args):  # 避免默认访问日志干扰断言输出。
            pass  # 静默丢弃服务端日志，断言直接读取 job.requests。

        # 用途　构造指定状态码、范围和载荷的 HTTP 响应
        # 参数　self 为处理器实例，从请求头读取 Range 和 If-Range，从 job 读取故障类型
        # 返回与影响　响应写入套接字，记录请求条件，无业务返回值
        # 上下游　本机 GET → do_GET → transfer._download 核查并接收
        # 例子与预期　正常续传 Range 为 bytes=3865- 时返回 206，正文应有 12,519 字节。
        def do_GET(self):  # 处理一次整件读取或分段续传请求。
            requested = self.headers.get("Range")  # 无 Range 时得到 None，表示客户端要整件。
            job.requests.append((requested, self.headers.get("If-Range")))  # 按请求顺序保留起始范围与条件标签。
            fault = job.fault  # 当前响应固定使用本次测试设定的故障。
            if fault == "denied":  # 模拟来源明确拒绝访问。
                self.send_error(403)  # 返回禁止访问状态码。
                return  # 不再发送正常文件内容。
            partial = requested and fault != "ignore"  # 客户端提出范围且服务端未忽略时，模拟部分响应。
            if partial and fault in ("412", "416"):  # 模拟条件不满足或范围无法满足，只有续传时触发。
                self.send_error(int(fault))  # 对应返回 412 或 416。
                return  # 结束当前响应，让客户端决定能否退回完整获取。
            start = int(requested[6:-1]) if partial else 0  # 从 bytes=3865- 提取数字 3865，整件请求从第 0 字节开始。
            etag = job.etag  # 默认沿用第一次下载时的对象标识。
            self.send_response(206 if partial else 200)  # 续传返回 206，整件返回 200。
            size = len(_DATA)  # 以完整对象长度为基准校验范围。
            if partial:  # 仅部分响应需要 Content-Range。
                if fault == "changed":  # 模拟服务器在两次请求之间更换了对象。
                    etag = '"changed"'  # 用不同强标签制造版本冲突。
                bounds = f"bytes {start}-{size - 1}/{size}"  # 末字节采用含端点下标，完整材料的末位为 16383。
                if fault == "range":  # 让响应起点偏离请求起点。
                    bounds = f"bytes 0-{size - 1}/{size}"  # 错报从 0 开始，检验客户端是否拒绝错误拼接。
                if fault != "missing-range":  # 单独模拟缺少区间说明的响应。
                    self.send_header("Content-Range", bounds)  # 把正确或故意错误的范围送给客户端。
            if etag:  # 允许测试完全省略对象标签。
                self.send_header("ETag", etag)  # 既可给出强标签，也可用弱标签测试拒绝续传。
            if fault != "overrun":  # 超长响应不声明长度，迫使客户端按实际字节数检查。
                mismatch = fault == "length" or (bool(partial) and fault == "range-length")  # length 影响整件。range-length 只在部分响应故意多报一字节。
                self.send_header("Content-Length", str(size - start + int(mismatch)))  # 正常剩余长度为 16,384 减起点，异常时加 1。
            if fault == "encoding":  # 模拟收到不期望的编码方式。
                self.send_header("Content-Encoding", "gzip")  # 只改头部标识，要求客户端拒绝按原始偏移处理。
            self.end_headers()  # 完成响应头后才传输正文。
            body = {"cut": _DATA[:_CUT], "corrupt": b"!" * size,  # 截断时只发前缀，损坏时改写每个字节但保留长度。
                    "overrun": _DATA + b"!"}.get(fault, _DATA[start:])  # 超长时额外发一字节，其他情形按实际起点发送。
            self.wfile.write(body)  # 客户端将从回环连接读取这些测试字节。

    with HTTPServer(("127.0.0.1", 0), Handler) as httpd:  # 只监听本机，由系统选择一个可用端口。
        # 用途　将下载请求送到隔离 HTTP 服务
        # 参数　url 为工具传入的来源名，此处不解析该主机。headers 是传输层构造的请求头
        # 返回与影响　返回回环连接的 HTTPResponse 对象
        # 上下游　替代 transfer._open → HTTPServer → 被测接收逻辑
        # 例子与预期　给出整件请求时本机服务收到 /unit，job.requests 记下空范围和空条件标签。
        def loopback(url, headers):  # 把原始请求的头转到测试服务，避免访问真实分发端。
            conn = HTTPConnection(*httpd.server_address, timeout=5)  # 使用操作系统选定的地址和端口，限制连接等待时间。
            conn.request("GET", "/unit", headers=headers)  # 固定测试资源路径，保留 Range 与 If-Range。
            return conn.getresponse()  # 让被测接收逻辑读取标准 HTTPResponse 对象。

        # 用途　在同一临时位置执行一次真实传输流程
        # 参数　url 默认为示例发行地址，spec 默认为合成数据的大小和摘要
        # 返回与影响　返回 None 或传播传输异常，累计计数与文件保留在 job
        # 上下游　用例调用 job.run → transfer.fetch → 本机响应或缓存复用
        # 例子与预期　撤销故障后再执行 job.run() 可补齐残片，第三次调用复用合格缓存。
        def run(url=_URL, spec=_SPEC):  # 把常用来源和校验规格放在测试默认参数中。
            transfer.fetch(url, job.dest, spec, job.metrics)  # 交给真实 fetch 处理缓存、断点、校验及最终替换。

        job.run = run  # 测试可以重复调用同一任务，并观察累计指标。
        monkeypatch.setattr(transfer, "_open", loopback)  # 保留来源校验，仅把实际联网步骤替为本机请求。
        monkeypatch.setattr(transfer, "_CHUNK", 1024)  # 小块读取使一次截断前会经历多次断点保存。
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)  # 以较短轮询间隔运行服务，便于用例结束后及时退出。
        thread.start()  # 启动后台服务，测试主线程可同步发请求。
        try:  # 即使用例中途断言失败也要停止服务。
            yield job  # 将可操作的任务交给用例，服务继续等待请求。
        finally:  # 用例结束后收回控制权。
            httpd.shutdown()  # 通知 serve_forever 退出轮询。
            thread.join()  # 等待线程结束，随后上下文关闭监听套接字。


# 用途　造出已验证的断流前缀并准备重试
# 参数　job 为 server 提供的任务对象
# 返回与影响　预期传输抛出异常，检查残片后清除故障，返回 None
# 上下游　中断相关用例 → interrupt → 下一次 job.run
# 例子与预期　interrupt(server) 后缓存残片长 3,865，目标尚未生成，网络累计 3,865 字节。
def interrupt(job):  # 建立一份可复查的残缺文件和断点状态。
    with pytest.raises(OSError):  # 接收字节不足必须显式失败。
        job.run()  # 发出初次整件请求，服务端仅送出前缀。
    assert not job.dest.exists() and job.part.read_bytes() == _DATA[:_CUT]  # 最终件未生成，暂存字节严格等于已接收内容。
    assert job.metrics == {"network_bytes": _CUT, "copied_bytes": 0}  # 只累计实际收到的 3,865 字节，离线复制量为零。
    job.fault = None  # 清除故障，为第二次请求保留本机断点。


# 用途　验证正常续传后直接复用缓存
# 参数　server 为隔离的下载任务
# 返回与影响　返回 None，断言请求次数、内容和修改时间
# 上下游　pytest → interrupt、server.run → 检查文件和计数
# 例子与预期　选择 test_resume_then_reuse，三次调用仅发两次请求，累计接收 16,384 字节。
def test_resume_then_reuse(server):  # 检验中断、续传和完整缓存复用三个连续阶段。
    interrupt(server)  # 先写出未完成的前缀。
    server.run()  # 再次提出同一任务，读取断点后补足剩余字节。
    assert server.requests == [(None, None), (f"bytes={_CUT}-", '"original"')]  # 两次请求分别为整件和从第 3865 个零基位置开始的条件续传。
    assert not server.part.exists() and not server.state.exists()  # 成功提交后清除残片和断点元数据。
    assert server.dest.read_bytes() == _DATA  # 拼接完成的内容必须逐字节等于原始样本。
    previous = server.dest.stat()  # 记下完整缓存文件的修改时间。
    server.run()  # 第三次调用应直接使用已核对的整件。
    assert len(server.requests) == 2 and server.metrics["network_bytes"] == len(_DATA)  # 请求总数仍为 2，网络累计量恰好是一份完整材料。
    assert previous.st_mtime_ns == server.dest.stat().st_mtime_ns  # 复用时保留原文件的纳秒级修改时间。


# 用途　验证异常区间或条件不能导致前缀误拼接
# 参数　server 为回环任务，fault 为指定的异常响应方式
# 返回与影响　返回 None，核对请求顺序、文件和累计流量
# 上下游　参数化用例 → 断流重试 → 观察完整读取
# 例子与预期　fault 为 changed 时标签不符，追加一次无条件请求，网络累计 20,249 字节。
@pytest.mark.parametrize("fault", ["changed", "range", "missing-range", "range-length", "412", "416", "ignore"])  # 枚举标签、区间、长度、错误码和忽略 Range 七类响应。
def test_mismatched_range_never_spliced(server, fault):  # 确认无效的部分响应不能接在旧文件末尾。
    interrupt(server)  # 先造成可续传的中断。
    server.fault = fault  # 为第二次请求选择异常行为。
    server.run()  # 允许被测逻辑改用完整对象结束下载。
    assert server.requests[1] == (f"bytes={_CUT}-", '"original"')  # 即使服务端不配合，客户端第二次也应先尝试按原标签续传。
    if fault != "ignore":  # 若忽略 Range 且已返回 200，可直接用该响应从头写。
        assert server.requests[2:] == [(None, None)]  # 其余异常应恰好再发一次不带范围的请求。
    assert server.dest.read_bytes() == _DATA  # 验证整件没有重复前缀或缺失字节。
    assert server.metrics["network_bytes"] == _CUT + len(_DATA)  # 初次截断加一次完整接收，未把无效分段当作可用数据。


# 用途　验证不可信的本地断点被弃用
# 参数　server 为回环任务，change 为来源或断点信息的变动类型
# 返回与影响　返回 None，检查两次请求均未带续传范围
# 上下游　参数化用例 → 更改一种依据 → 重新获取并检查
# 例子与预期　change 为 prefix 时同长内容发生变化，重试必须从零开始，最终字节与样本相同。
@pytest.mark.parametrize("change", ["origin", "prefix", "offset", "state", "weak", "no-tag"])  # 逐项生效的变化分别涉及来源、内容、长度、元数据和标签可信度。
def test_untrusted_checkpoint_restarts_from_zero(server, change):  # 检验本地断点失去可信依据时从头获取。
    if change in ("weak", "no-tag"):  # 这两例要在建立初始断点之前改动标签。
        server.etag = 'W/"weak"' if change == "weak" else None  # 服务器给出弱验证器或完全省略 ETag。
    interrupt(server)  # 生成中断前的本机材料并撤销截断。
    if change == "prefix":  # 模拟暂存前缀被同长度的其他内容替换。
        server.part.write_bytes(b"!" * _CUT)  # 文件大小没变，只有重算摘要能识别。
    elif change == "offset":  # 单独测试偏移与磁盘实际长度不一致。
        server.part.write_bytes(_DATA[:_CUT - 1])  # 少保留一个字节，元数据仍指向旧偏移。
    elif change == "state":  # 模拟保存断点时元数据写入被中断。
        server.state.write_bytes(b"{")  # 留下无法解析的 JSON 起始符。
    server.run(_HUB if change == "origin" else _URL)  # 仅在来源变化例切换地址，所有实际请求仍在本机。
    assert server.requests == [(None, None)] * 2  # 两次均发整件请求，失效断点没有参与续传。
    assert server.dest.read_bytes() == _DATA  # 用完整原件检查恢复结果。
    assert server.metrics["network_bytes"] == _CUT + len(_DATA)  # 重头接收会多消耗原来已取得的前缀长度。


# 用途　检查传输异常下旧缓存保护及再试
# 参数　server 为回环任务，fault 指定五种失败之一
# 返回与影响　返回 None，更新失败时检测旧文件是否保持原状
# 上下游　pytest → 错误响应 → 旧文件核验 → 修复后重试
# 例子与预期　fault 为 denied 时错误含 403，旧问号字节保留，撤销故障后更新成功。
@pytest.mark.parametrize("fault", ["length", "corrupt", "encoding", "overrun", "denied"])  # 对长度、内容、编码、超量和拒绝访问分别造错。
def test_bad_transfer_not_published(server, fault):  # 检查传输失败期间旧缓存得以保留。
    server.fault = fault  # 设置本次响应错误，替代默认的截断故障。
    server.dest.write_bytes(b"?" * len(_DATA))  # 预置同长度的旧内容，让摘要检查触发真实传输分支。
    with pytest.raises((OSError, ValueError)) as error:  # 接收、状态或内容校验错误都不能作为成功返回。
        server.run()  # 尝试以不合格的响应更新缓存。
    if fault == "denied":  # 访问被拒时要求保留可供判断的状态码。
        assert "403" in str(error.value)  # 错误文本应含 403。
    assert server.dest.read_bytes() == b"?" * len(_DATA)  # 失败后旧文件仍逐字节保持原状。
    server.fault = None  # 修正服务器响应后重试。
    server.run()  # 同一目标重新经历完整获取和核验。
    assert server.dest.read_bytes() == _DATA  # 通过校验后才能替换为真实测试内容。


# 用途　拒绝有链接关系或类型不合要求的缓存对象
# 参数　server 为临时任务，slot 指定三类位置，kind 指定三类对象
# 返回与影响　返回 None，预期无请求记录，原件未改
# 上下游　两组参数生成九例 → transfer.fetch → 查磁盘及请求日志
# 例子与预期　slot 为 dest 且 kind 为 hardlink 时拒绝使用目标，原件仍为 private。
@pytest.mark.parametrize("slot", ["part", "state", "dest"])  # 分别替换残片、元数据和最终缓存三处位置。
@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory"])  # 每一位置再测试符号链接、硬链接、目录三种对象。
def test_reject_non_private_cache_entry(server, slot, kind):  # 形成九个拒绝不安全缓存的独立场景。
    target = getattr(server, slot)  # 取出待替换的缓存位置。
    original = target.parent / "untouched"  # 同目录另设一个不属于下载任务的文件。
    original.write_bytes(b"private")  # 用固定内容作为原件未被改写的证据。
    if kind == "directory":  # 第一类冲突是将预期文件位置占作目录。
        target.mkdir()  # 实际建目录以触发常规文件类型检查。
    elif kind == "symlink":  # 第二类使用符号链接指向受保护文件。
        target.symlink_to(original)  # 若错误跟随此链接，会影响原件。
    else:  # 剩下的场景为两个文件名共用一个文件对象。
        os.link(original, target)  # 用硬链接使链接计数大于 1。
    with pytest.raises((OSError, ValueError)):  # 三类目标都应在发请求前拒绝。
        server.run()  # 走同一传输入口检查目标和临时材料。
    assert not server.requests and original.read_bytes() == b"private"  # 请求列表应为空，受保护文件内容不能改变。


# 用途　校验首个来源网址的边界
# 参数　server 为本机服务，url 为各个不允许的地址
# 返回与影响　返回 None，断言在发请求前抛出 ValueError
# 上下游　pytest → fetch 检查来源 → 核对回环请求数
# 例子与预期　来源含查询参数时抛出 ValueError，服务收到的请求数为零。
@pytest.mark.parametrize("url", ["http://github.com/a", "https://username@github.com/a",  # 检查非加密地址以及包含用户信息的地址。
                                 "https://github.com.evil.invalid/a", "https://github.com:80/a",  # 覆盖伪装域名后缀和额外端口。
                                 "https://github.com/a?key=sentinel"])  # 带查询参数的地址也不接受。
def test_reject_unapproved_url(server, url):  # 在网络请求发生前核查来源限制。
    with pytest.raises(ValueError):  # 不受支持的地址应报参数错误。
        server.run(url)  # 传入当前反例，保持其余规格有效。
    assert not server.requests  # 本机服务不应收到请求。


# 用途　区分初次请求与跳转请求的授权范围
# 参数　monkeypatch 临时替换环境与请求器，url 为起点，cdn 是允许的内容主机
# 返回与影响　返回 None，只在内存中核对请求头及被拒的跳转
# 上下游　pytest → transfer._open → 重定向处理器 → 断言
# 例子与预期　从示例模型仓库跳转后，授权头消失，Range 仍为 bytes=30-。
@pytest.mark.parametrize("url,cdn", [(_HUB, "cas-bridge.xethub.hf.co"),  # 测试模型仓库跳转到其允许的分发主机。
                                     (_URL, "release-assets.githubusercontent.com")])  # 同时覆盖发行附件跳转到相应内容主机。
def test_redirects_keep_range_but_not_token(monkeypatch, url, cdn):  # 对比两类原始地址和重定向后的请求头。
    # 用途　模拟发请求并核对跳转前后的头
    # 参数　request 为初始请求对象，timeout 为请求器传入的时限，在内存中无需等待
    # 返回与影响　仅执行断言，返回 None
    # 上下游　_open → fake_open → redirect_request
    # 例子与预期　初次来源为示例发行站时原请求没有 Authorization，跳转后也不携带该头。
    def fake_open(request, timeout):  # 用内存断言代替实际建立连接。
        assert request.has_header("Authorization") == (url == _HUB)  # 只有模型仓库初次请求才可以收到示例授权头。
        redirected = handler.redirect_request(request, None, 302, "", {}, "https://" + cdn + "/a")  # 构造合法的 302 跳转，让实际处理器创建下一次请求。
        assert not redirected.has_header("Authorization")  # 跳转后不能携带原主机的授权头。
        assert redirected.get_header("Range") == "bytes=30-"  # 目标仍应从第 30 个零基位置继续请求。

    # 用途　把真实跳转规则接到模拟请求器
    # 参数　guard 为按起始主机建立的重定向处理器
    # 返回与影响　返回含 open 属性的对象，并向外层测试保存 guard
    # 上下游　替代 build_opener → fake_opener → fake_open
    # 例子与预期　调用返回对象的 open 会进入本机断言逻辑，handler 可用于后续反例。
    def fake_opener(guard):  # 捕获真实重定向处理器以便验证其规则。
        nonlocal handler  # 把处理器保存在本测试函数的变量中。
        handler = guard  # 记录当前来源对应的允许域名集合所在对象。
        return SimpleNamespace(open=fake_open)  # 模拟具有 open 方法的请求器。

    handler = None  # 声明供两个嵌套函数共享的初始位置。
    monkeypatch.setenv("HF_TOKEN", "synthetic-test-value")  # 只注入临时合成值，测试结束后恢复原环境。
    monkeypatch.setattr(transfer, "build_opener", fake_opener)  # 替换请求器工厂，全程不向分发主机发请求。
    transfer._open(url, {"Range": "bytes=30-"})  # 用保留的请求头构造逻辑触发上述检查。
    for redirect in ("http://" + cdn, "https://invalid.example/", "https://user@" + cdn):  # 再测试降级连接、未知域名和带用户信息的跳转。
        with pytest.raises(ValueError):  # 这些地址都应在构造后续请求前拒绝。
            handler.redirect_request(Request(url), None, 302, "", {}, redirect)  # 复用同一个处理器测试不合法的重定向。


# 用途　防止底层异常细节出现在公开错误中
# 参数　monkeypatch 为请求替换器，tmp_path 为临时缓存所在位置
# 返回与影响　返回 None，断言异常文本及上下文显示策略
# 上下游　pytest → 替代网络请求 → transfer.fetch 处理异常
# 例子与预期　触发含 sensitive 的模拟异常后，外层 OSError 文本不含该词。
def test_errors_do_not_disclose_private_request_data(monkeypatch, tmp_path):  # 检查异常输出不会暴露底层请求细节。
    # 用途　模拟携带私密细节的连接错误
    # 参数　url 与 headers 保留被替代函数的接收接口，均不外发
    # 返回与影响　始终抛出含合成文本的 OSError
    # 上下游　传输层调用 _open → refused → fetch 重新报告错误
    # 例子与预期　调用 refused 时原异常包含 sensitive，供上层核查脱敏结果。
    def refused(url, headers):  # 用合成异常模拟包含敏感信息的网络错误。
        raise OSError("sensitive response or signed URL")  # 故意使底层错误消息含待过滤的标记。

    monkeypatch.setattr(transfer, "_open", refused)  # 将实际发请求的步骤替换为抛出异常。
    with pytest.raises(OSError) as exc:  # 既要求失败，也保留异常对象检查公开文本。
        transfer.fetch(_URL, tmp_path / "unit", _SPEC, {"network_bytes": 0})  # 使用独立临时位置，确保没有完整缓存可直接复用。
    assert "sensitive" not in str(exc.value) and exc.value.__suppress_context__  # 公开错误不得含标记，并须抑制默认的底层异常展示。


# 用途　检查等待响应期间发生的文件掉换
# 参数　server 为本机任务，monkeypatch 替换连接步骤，kind 指定软链接或硬链接
# 返回与影响　返回 None，预期写入失败且原文件不变
# 上下游　pytest → swap_on_request → 接收与打开文件 → 断言
# 例子与预期　kind 为 hardlink 时目标链接数变化，写入被拒绝，最终文件未生成。
@pytest.mark.parametrize("kind", ["symlink", "hardlink"])  # 在检查之后分别植入符号链接和硬链接。
def test_swapped_partial_not_followed(server, monkeypatch, kind):  # 检查等待响应期间临时目标被替换的情形。
    original = server.dest.parent / "untouched"  # 使用独立文件保存不属于任务的内容。
    original.write_bytes(b"private")  # 记录固定字节，供最终核对。
    local_open = transfer._open  # 保存已经指向回环服务的请求函数。

    # 用途　在临时文件核查后人为改变其指向
    # 参数　url、headers 原样传给本机连接函数，链接类型来自外层 kind
    # 返回与影响　在临时位置建立链接并返回本机响应
    # 上下游　连接调用 → swap_on_request → transfer._receive 再查目标
    # 例子与预期　kind 为 symlink 时收到响应前已换入符号链接，随后尝试写入应失败。
    def swap_on_request(url, headers):  # 在完成最初路径检查后、接收正文前改变临时位置。
        if kind == "symlink":  # 第一种情形是把临时文件名改为转向其他位置。
            server.part.symlink_to(original)  # 创建到受保护原件的符号链接。
        else:  # 另一种情形让该文件名直接引用原件。
            os.link(original, server.part)  # 建硬链接验证打开文件后还会检查链接数。
        return local_open(url, headers)  # 返回实际本机响应，让后续文件写入保护发挥作用。

    monkeypatch.setattr(transfer, "_open", swap_on_request)  # 模拟定位文件后、尝试打开写入前的时序变化。
    with pytest.raises(OSError):  # 传输层应报告失败，不能继续替换。
        server.run()  # 触发位置被掉换的请求。
    assert original.read_bytes() == b"private" and not server.dest.exists()  # 确认原件内容保全且未发布新缓存。
