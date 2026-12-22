"""Fully offline FP32 encoder. No downloaded or unverified model code is imported."""  # 离线生成双向平均的单精度特征，模型实现须先通过来源检查。

import csv  # 用固定方言生成制表符索引。
import hashlib  # 分别累计矩阵写入和回读的二进制指纹。
import importlib  # 按已验证的名字导入三个实现模块。
import importlib.util  # 从指定目录构建包说明。
import sys  # 动态模块须先登记才支持包内相对导入。
import tempfile  # 只在临时目录展开审核过的源码。
import uuid  # 防止本次模型命名与已有模块冲突。
from contextlib import contextmanager  # 确保退出后清理临时包。
from itertools import islice  # 从长迭代器截取固定大小的窗口。
from pathlib import Path  # 将清单相对名与本机根分开。

import numpy as np  # NumPy 管理磁盘矩阵和逐行回读。
from common import (  # 与控制层共用文件名和身份校验。
    F_META,  # 编码回执存储完整性与资源记录。
    FEATURES,  # 特征正文为 NPY。
    INDEX,  # 索引把矩阵行关联到单位。
    INDEX_FIELDS,  # 表头需与预测核查一致。
    Error,  # 保留应用定义的失败种类。
    asset_rows,  # 取得受信资产清单。
    digest,  # 验证内存中的源码字节。
    error_code,  # 区分资源不足与模型计算失败。
    require,  # 统一检查输入输出约束。
    sha,  # 计算整个文件的身份。
    space,  # 落盘前估算容量。
    verified_assets,  # 只选本阶段所需的资产。
    write_json,  # 以严格 JSON 写回编码依据。
)  # 本模块不负责决定记录是否跳过。


# 用途　核准离线编码资产
# 参数　cfg 为生效配置
# 返回与影响　按文件名索引的 Path 字典
# 上下游　save_features → verified_assets → _classes
# 例子与预期　11 个资产均匹配时可取 model.safetensors；同名异内容报 11。
def verify_encoder(cfg):  # 核准离线编码资产。
    return verified_assets(cfg, "encode")  # 限定编码阶段，避免为预览或编码加载随机森林。


# 用途　在隔离命名空间中加载冻结类
# 参数　files 为资产路径表
# 返回与影响　上下文中产出配置、编码器和分词器三个类
# 上下游　save_features 传入已核文件字典 → 三个加载器
# 例子与预期　进入 with 可解包三个类，退出后不再保留临时包名。
@contextmanager  # 将类的可用范围限定在这次推理中。
def _classes(files):  # 在隔离命名空间中加载冻结类。
    # Materialize only the verified four Python files. No arbitrary vendor search path.
    namespace = "_verified_nt_" + uuid.uuid4().hex  # 每次使用新的私有包名。
    with tempfile.TemporaryDirectory() as directory:  # 临时文件在离开时由上下文释放。
        base = Path(directory)  # 限定生成模块的根目录。
        for spec in asset_rows():  # 按清单枚举，拒绝自动扫描同目录其他脚本。
            if spec["path"].startswith("vendor/"):  # 模型参数文件不作为可执行源码展开。
                name = Path(spec["path"]).name  # 取相对名称末段。
                data = files[name].read_bytes()  # 一次性读取待执行的源码。
                require(digest(data) == spec["sha256"], "Encoder source changed", 11)  # 检查读取后字节，防止校验后内容替换。
                (base / name).write_bytes(data)  # 仅复制通过验证的内容。
        definition = importlib.util.spec_from_file_location(  # 从已知入口生成模块规格。
            namespace, base / "__init__.py", submodule_search_locations=[directory]  # 把相对导入的查找范围设为本次临时包。
        )  # 规格就绪后才能实例化。
        package = importlib.util.module_from_spec(definition)  # 先得到空模块对象。
        sys.modules[namespace] = package  # 执行初始化前确保包内引用能找到自己。
        try:  # 导入失败也必须注销包名。
            definition.loader.exec_module(package)  # 实际运行已核准的初始化模块。
            modules = [  # 三个组件按固定顺序取得。
                importlib.import_module(namespace + "." + name)  # 用完整限定名避免选到同名全局模块。
                for name in (  # 只解析下面列出的实现。
                    "configuration_ntv3_pretrained",  # 提供模型结构参数类。
                    "modeling_ntv3_pretrained",  # 提供前向计算类。
                    "tokenization_ntv3",  # 提供碱基转词元的类。
                )  # 三个名字的顺序也是后面的解包顺序。
            ]  # 保留模块引用直到类用完。
            yield (  # 把类交给加载流程，尚未实例化任何权重。
                modules[0].Ntv3PreTrainedConfig,  # 第一个类解释本地配置。
                modules[1].NTv3PreTrained,  # 第二个类载入权重。
                modules[2].NTv3Tokenizer,  # 第三个类生成整数输入。
            )  # 调用方离开 with 后从此处继续。
        finally:  # 无论成功与否都清理临时导入。
            for key in list(sys.modules):  # 遍历键快照，允许在循环里修改模块字典。
                if key == namespace or key.startswith(namespace + "."):  # 只选本次包本身及子模块。
                    del sys.modules[key]  # 不会注销别的模型或标准库。


# 用途　计算单个单位的补齐长度
# 参数　length 为碱基长度
# 返回与影响　正整数宽度
# 上下游　iter_batches、encode_batch → 输入宽度
# 例子与预期　padded(200) 得到 256，padded(256) 仍为 256。
def padded(length):  # 计算单个单位的补齐长度。
    return ((length + 127) // 128) * 128  # 向上对齐到 128 的整数倍，例如 129 变成 256。


# 用途　形成受双重上限约束的同宽批
# 参数　units 为单位流，limit 为批量限制，budget 为长度预算，free 为剩余资源
# 返回与影响　逐批产出单位列表
# 上下游　save_features 传单位流、条数和基数预算及可选显存查询 → encode_batch
# 例子与预期　两条长度 200 和 220 的记录在 limit=2、budget=512 时可同批。
def iter_batches(units, limit, budget, free=None):  # 形成受双重上限约束的同宽批。
    """Bound both records and padded bases. Only equal-size buckets share a forward pass."""  # 分组既受条数限制，也受补齐后碱基总量限制。
    pending = []  # 暂存同宽单位。
    cap = 1  # 最保守时单条尝试。
    previous = None  # 首批尚未确定补齐宽度。
    for unit in units:  # 单位为矩阵行、单位号、序列、摘要四元组。
        width = padded(len(unit[2]))  # 第三项是原始单位序列。
        if pending and (width != previous or len(pending) >= cap):  # 宽度变化或上限已到就交出当前批。
            yield pending  # 先发出旧批，当前单位尚未入批。
            pending = []  # 新建列表，避免清空调用者手中的批。
        if not pending:  # 每批开始时重新估算。
            available = budget  # CPU 先用配置的基数预算。
            if free is not None:  # 只有 CUDA 分支提供查询函数。
                available = min(available, max(0, free() - 512 * 2**20) // (512 * 1024))  # 预留 512 MiB，用可用字节粗估额外上限，并非显存保证。
            cap = max(1, min(limit, available // width))  # 对条数和长度预算取小，仍允许单条尝试。
            previous = width  # 后续成员必须保持这个宽度。
        pending.append(unit)  # 保留原矩阵位置，批内位置不能替换它。
    if pending:  # 末尾凑不满批也必须计算。
        yield pending  # 交出最后一组，避免最后几行无特征。


# 用途　从两个方向提取同一批特征
# 参数　batch 为同批单位，model 为计算对象，tokenizer 为词元转换器，device 为计算设备，torch 为张量库
# 返回与影响　float32 数组，形状 B×1536
# 上下游　save_features 传单位、模型、分词器、设备和 torch → scatter_window
# 例子与预期　单条长 200 时宽度 256，按原长池化得到 1×1536。
def encode_batch(batch, model, tokenizer, device, torch):  # 从两个方向提取同一批特征。
    seqs = [row[2] for row in batch]  # 从单位元组抽取文本，位置仍由 batch 持有。
    width = padded(max(map(len, seqs)))  # 同批用统一宽度 W。
    lengths = torch.tensor(list(map(len, seqs)), device=device)  # 在目标设备生成 B 个真实长度。
    original = torch.arange(width, device=device).unsqueeze(0) < lengths.unsqueeze(1)  # 广播为 B×W 掩码，只标记原始碱基位置。
    complement = str.maketrans("ACGTN", "TGCAN")  # 反向互补时 N 仍映射到 N。
    means = []  # 这里暂存两个方向各 B×1536 的结果。
    with torch.inference_mode():  # 推理不记录求导图。
        for reverse in (False, True):  # 两次前向使用同一组参数。
            data = [  # 分方向组织等长输入文本。
                (s.translate(complement)[::-1] if reverse else s).ljust(width, "N") for s in seqs  # 先对原文反向互补，再在右侧补 N。
            ]  # 原文中存在的 N 与人工补位靠位置区分。
            tokens = tokenizer(data, add_special_tokens=False, padding=False, return_tensors="pt")[  # 文本已补齐，不再添加特殊词元或额外填充。
                "input_ids"  # 取分词器返回的整数编号张量。
            ].to(device)  # 编号与模型必须在相同设备上。
            require(tuple(tokens.shape) == (len(data), width), "Tokenizer length", 30)  # 每个碱基须对应一个词元。
            result = model(  # 执行当前方向的前向计算。
                input_ids=tokens,  # 以 B×W 整数编号作为输入。
                output_attentions=False,  # 这里不读取注意力矩阵。
                output_hidden_states=True,  # 要求返回层表示供池化。
                return_dict=True,  # 用命名属性定位隐藏层。
            )  # 输出尚未按有效长度平均。
            hidden = result.hidden_states[-1]  # 最后一层提供逐碱基表示。
            require(tuple(hidden.shape) == (len(data), width, 1536), "Hidden shape", 30)  # 最后一维须与森林输入特征数相同。
            mean = (hidden.float() * original.unsqueeze(-1)).sum(dim=1, dtype=torch.float32)  # 掩码扩成 B×W×1，排除补位并沿宽度求和。
            means.append((mean / lengths[:, None].float()).cpu().numpy())  # 按各自真实长度平均，移到主机并转为 NumPy 数组。
            del result, hidden, tokens, mean  # 尽早释放这一方向的中间张量。
    return (means[0] + means[1]) / np.float32(2)  # 两方向等权平均，输出 B×1536，保持 float32。


# 用途　按特征位置恢复批次顺序
# 参数　window 为当前窗口，results 为批量结果，destination 为目标矩阵，writer 为输出器，start 为起点，hasher 为增量摘要器
# 返回与影响　就地更新矩阵、索引与摘要，返回 None
# 上下游　save_features 给原窗口、批结果、目标矩阵、索引流、起点和摘要器 → 预测索引
# 例子与预期　先算位置 1 再算位置 0，索引仍按 0、1；两次写 0 会被拒绝。
def scatter_window(window, results, destination, writer, start, hasher):  # 按特征位置恢复批次顺序。
    """Bound the reorder buffer. Only positions, never IDs or sequence equality, define identity."""  # 重排只发生在小窗口内，回填始终依据原位置。
    seen = set()  # 记录本窗口已完成的位置。
    for batch, values in results:  # 每个批次带着原单位一起返回。
        require(  # 先验整批再写，错误批不能留下可信索引。
            values.shape == (len(batch), 1536)  # 每个批次成员必须恰有一个 1536 维向量。
            and np.isfinite(values).all()  # NaN 或无穷都不能传给森林。
            and values.dtype == np.float32,  # 阻止精度无意变化。
            "Invalid feature batch",  # 错误提示标出特征批次。
            30,  # 编码计算错误与输入问题分开。
        )  # 通过后可一一对应成员和行。
        for item, value in zip(batch, values, strict=True):  # 严格配对，长度不相等立即中止。
            pos = item[0]  # 取全局特征行号。
            require(  # 同时检查边界、唯一性和原始内容。
                start <= pos < start + len(window)  # 全局行必须落在当前连续窗口。
                and pos not in seen  # 同一位置禁止重复写入。
                and window[pos - start] == item,  # 减去窗口起点后必须还原原始四元组。
                "Duplicate, displaced or out-of-range row",  # 一处错位就不能信任后续回填。
            )  # 定位无误后才接触目标行。
            destination[pos] = value  # 从批内顺序还原全局矩阵位置。
            require(np.array_equal(destination[pos], value), "Write-back mismatch")  # 回读当前行确认写入无损。
            seen.add(pos)  # 只把成功写入的位置计入已完成集合。
    require(len(seen) == len(window), "Incomplete window")  # 防止静默漏掉某个批次。
    for i, (pos, unit, seq, fingerprint) in enumerate(window, start):  # 再按窗口原序生成索引，与计算先后解耦。
        require(pos == i and digest(seq.encode()) == fingerprint, "Unit identity mismatch")  # 检查连续位置和单位内容摘要。
        writer.writerow([pos, unit, len(seq), fingerprint])  # 写出特征行号、单位号、真实长度和摘要。
        hasher.update(destination[pos].tobytes())  # 按矩阵原序更新数据区指纹。


# 用途　完成编码并核实三件产物
# 参数　out 为暂存目录，units 为单位流，total 为本阶段总量，cfg 为生效配置，context 为计算依据，monitor 为进度对象
# 返回与影响　返回 None，在 out 下生成特征、索引、回执
# 上下游　advance 提供临时根、单位流、N、配置、阶段上下文、进度 → 验证与预测
# 例子与预期　T6 direct 得到 3×1536；weighted 得到 5×1536。
def save_features(out, units, total, cfg, context, monitor):  # 完成编码并核实三件产物。
    monitor.begin("encode", total, "checking assets")  # 编码进度的分母是就绪单位 N。
    paths = verify_encoder(cfg)  # 先核模型、词表及配套源码。
    try:  # 按需导入运行库。
        import torch  # 预览和零单位路径无需加载 PyTorch。
    except ImportError as exc:  # 缺少依赖时没有可执行的计算环境。
        raise Error(11, str(exc)) from exc  # 返回环境错误 11。
    device = cfg["device"]  # 实际设备由最终生效配置决定。
    if device == "cuda":  # 显卡专用设置只在请求 CUDA 时启用。
        require(torch.cuda.is_available(), "CUDA unavailable for NTv3. Check the GPU and PyTorch, or use --device cpu on a new run or step encode. Resume keeps its original plan.", 11)  # 不允许缺显卡时隐式切换处理器。
        torch.backends.cuda.matmul.allow_tf32 = False  # 关闭矩阵乘的 TF32 路径。
        torch.backends.cudnn.allow_tf32 = False  # 卷积同样坚持单精度口径。
        torch.backends.cudnn.benchmark = False  # 避免按输入形状动态搜索内核。
        torch.cuda.reset_peak_memory_stats()  # 单独统计本阶段峰值。
    torch.manual_seed(42)  # 设置本次推理随机种子。
    torch.set_num_threads(cfg["threads"])  # 限制主机侧计算线程。
    space(out, total * 6400 + 65536)  # 按每行数据和索引余量估算所需空间。
    (out / FEATURES).parent.mkdir(parents=True, exist_ok=True)  # 目标为临时产物目录，提交由控制层处理。
    destination = np.lib.format.open_memmap(  # 创建带 NPY 头的可写内存映射。
        out / FEATURES, mode="w+", dtype="float32", shape=(total, 1536)  # 预分配 N×1536 行主序单精度数据。
    )  # 后续每次只更新所需行。
    count = bases = batch_count = peak_batch = 0  # 分别跟踪单位、真实碱基、批次数、实际最大批量。
    try:  # 无论哪个环节失败都要关闭写映射。
        with (  # 同时管理模型类的生命周期和索引流。
            _classes(paths) as classes,  # 从已核资产中取得三个实现类。
            (out / INDEX).open("x", encoding="utf8", newline="") as stream,  # 独占创建，防止覆盖已有索引。
        ):  # 两个上下文都就绪再写。
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")  # 显式锁定制表符与换行。
            writer.writerow(INDEX_FIELDS)  # 首行提供四个固定字段。
            home = paths["model.safetensors"].parent  # 以核准权重所在目录作为本地加载根。
            params, encoder, tokenizer_class = classes  # 解包配置、前向模型和分词器类。
            model_config = params.from_pretrained(home, local_files_only=True)  # 只从磁盘解释模型结构。
            tokenizer = tokenizer_class.from_pretrained(home, local_files_only=True)  # 使用同目录词表，不联网获取实现。
            model = (  # 将加载、移动和推理设置串在一起。
                encoder.from_pretrained(  # 使用冻结的预训练参数。
                    home, config=model_config, local_files_only=True, dtype=torch.float32  # 指定 FP32，并禁止缺文件时联网补齐。
                )  # 此时模型权重已在内存中。
                .to(device)  # 按请求移到计算设备。
                .eval()  # 关闭训练时才需要的随机行为。
            )  # 保留可直接前向的模型实例。
            require(next(model.parameters()).dtype == torch.float32, "FP32 required", 11)  # 检查实际参数精度，不能只信配置值。
            free = (lambda: torch.cuda.mem_get_info()[0]) if device == "cuda" else None  # 每批可重新查询当前设备空闲字节。
            matrix_hash = hashlib.sha256()  # 累计特征裸数据的身份。
            source = iter(units)  # 从重读阶段惰性取得单位。
            while window := list(islice(source, 16)):  # 最多保留 16 个待排单位，最后一窗允许不足。
                ordered = sorted(window, key=lambda row: padded(len(row[2])))  # 按补齐宽度稳定排序，提高同宽合批机会。
                batches = list(  # 先确定本窗口分组。
                    iter_batches(ordered, cfg["batch_size"], cfg["max_batch_bases"], free)  # 结合用户上限、碱基预算和设备可用量。
                )  # 批次列表只持有当前窗口引用。
                values = (  # 构造惰性结果流，避免一次算完全部批次。
                    (batch, encode_batch(batch, model, tokenizer, device, torch))  # 将每个向量块与原输入配对。
                    for batch in batches  # 每个同宽批独立前向。
                )  # 矩阵在下游按需消费。
                scatter_window(window, values, destination, writer, count, matrix_hash)  # 以 count 为窗口起始行，按位置回填。
                count += len(window)  # 全窗核对完成才推进位置。
                bases += sum(len(row[2]) for row in window)  # 资源统计不包含人工补齐。
                batch_count += len(batches)  # 批次数可大于窗口数。
                peak_batch = max(peak_batch, max(map(len, batches)))  # 记录实际峰值，便于与配置上限对照。
                monitor.tick(count, f"batch={len(batches[-1])}", bases)  # 终端同时呈现行数、末批大小和真实碱基。
            del model  # 编码结束释放模型对象。
            if device == "cuda":  # 只在使用显卡时清理分配器缓存。
                torch.cuda.empty_cache()  # 归还空闲缓存，不会释放仍被引用的张量。
        require(count == total, "Incomplete features")  # 产出的矩阵行数必须与准备计划相同。
        destination.flush()  # 刷新磁盘映射再回读。
        monitor.emit()  # 发出本阶段最后一次进度。
    except (Error, OSError, MemoryError):  # 原有业务错误、存储和内存异常保留分类。
        raise  # 不把这些异常改写成统一计算失败。
    except Exception as exc:  # 处理前向计算等其他异常。
        raise Error(31 if error_code(exc) == 31 else 30, f"Encoding failed: {exc}") from exc  # 显存不足按资源错误 31，其余按计算错误 30。
    finally:  # 释放写入视图，防止影响下游访问。
        del destination  # 只读校验使用新映射。
    reread = np.load(out / FEATURES, mmap_mode="r", allow_pickle=False)  # 禁用 pickle，按只读内存映射重新打开。
    checked = hashlib.sha256()  # 建立独立的回读哈希。
    for i in range(0, total, 512):  # 每次检查至多 512 行。
        checked.update(reread[i : i + 512].tobytes())  # 按原序添加回读的二进制数据。
    require(checked.digest() == matrix_hash.digest(), "Feature round trip")  # 回读指纹必须等于写入时累计的指纹。
    meta = dict(  # 将本次工作条件与实际产物写到同一回执。
        context,  # 继承运行身份、输入、规则版本等。
        data_sha256=checked.hexdigest(),  # 纯矩阵数据摘要不含 NPY 头。
        device=device,  # 记录实际运行设备。
        batch_limit=cfg["batch_size"],  # 配置上限不代表实际批量。
        peak_batch=peak_batch,  # 实际出现过的最大批量。
        batches=batch_count,  # 前向批次数按输入组累计。
        shape=[total, 1536],  # 把预期行列写给下游。
        dtype="float32",  # 声明每个元素占四字节。
        bases=bases,  # 记录原始单位总长度。
        index_sha256=sha(out / INDEX),  # 索引改变会使下游核验失败。
        features_sha256=sha(out / FEATURES),  # 文件摘要覆盖头部与全部数据。
        metrics=monitor.metrics(),  # 附上当前阶段资源快照。
        fp32=True,  # 记录实际按单精度计算。
        tf32=False,  # 注明已禁用 TF32。
        cuda_runtime=torch.version.cuda,  # 记录 PyTorch 构建对应的 CUDA 版本。
        gpu=torch.cuda.get_device_name() if device == "cuda" else None,  # 仅显卡运行记录设备名称。
        gpu_peak_bytes=torch.cuda.max_memory_allocated() if device == "cuda" else None,  # 只计框架追踪到的分配峰值。
    )  # 至此三件产物可做一致性核验。
    write_json(out / F_META, meta)  # 最后生成 features.json，控制层随后整组提交。
