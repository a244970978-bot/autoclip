# 可选的中文原声复听：Whisper large-v3（尚未下载）

**本提案不是批准或安装记录。** 它只允许在另行同意后，手动选择较大模型，复听候选的同一开头与核心，或把原片从头听完，与当前字幕逐句对照。后者单次只运行所选模型的两个错开窗口，不是两个模型的共识。不替换默认 small、不自动跑全片、不因对照失败换云端，更不以“大模型听到了”代替原声/语义核验和人工审片。

## 已查明的来源、版本和许可

- 只选 [SYSTRAN 的固定 CTranslate2 转换版本](https://huggingface.co/Systran/faster-whisper-large-v3/tree/edaa852ec7e145841d8ffdb056a99866b5f0a478)。[转换说明](https://huggingface.co/Systran/faster-whisper-large-v3/blob/edaa852ec7e145841d8ffdb056a99866b5f0a478/README.md) 指明来源为 OpenAI multilingual large-v3、存储精度 FP16，附带分词器和预处理配置（large-v3 使用 128 个 Mel bins）。该仓声明支持中文。
- **权重声明并非全部相同**：SYSTRAN 转换仓的卡标 MIT；其指向的 [OpenAI 在 Hugging Face 的原模型卡](https://huggingface.co/openai/whisper-large-v3/blob/main/README.md) 标 Apache-2.0；[OpenAI Whisper 项目 README 的 License 段](https://github.com/openai/whisper#license) 则把代码和模型权重一起描述为 MIT。不能仅凭 faster-whisper 推理代码的 MIT 许可，覆盖这些来源差异。保留全部来源与声明；此处只提议本机测试，不打包再分发权重。对再分发、商用授权或合并声明有疑义，先查明。
- 大模型的训练规模和多语言评测使它值得对照，不证明它在当前采访中一定更准。尤其不能保证人名、术语、旧字幕中的偏移都能靠换模型纠正。

## 五个文件：共 3,090,835,702 字节（3.091 GB，约 2.88 GiB）

校验依据：[发布者固定树](https://huggingface.co/Systran/faster-whisper-large-v3/tree/edaa852ec7e145841d8ffdb056a99866b5f0a478)、[HF 元数据接口](https://huggingface.co/api/models/Systran/faster-whisper-large-v3?blobs=true) 与[可检查的机器清单](LARGE_V3_LOCAL_REHEAR.json)。模型仓库/下载地址、文件名、精确字节数与指纹均固定；不下载 README、缓存、Python 依赖或备用模型。不把其中任何一个文件放入 Git。

| 文件 | 字节数 | 用途及核验方式 |
|---|---:|---|
| model.bin | 3,087,284,237 | 转换后的实际权重；对文件内容算 LFS SHA-256：`69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1`。Git 指针和 Xet 缓存键不是文件的 SHA-256。 |
| config.json | 2,394 | CTranslate2 解码配置；Git blob SHA-1 |
| preprocessor_config.json | 340 | large-v3 的声学特征提取配置；Git blob SHA-1 |
| tokenizer.json | 2,480,617 | 本地分词和解码；Git blob SHA-1 |
| vocabulary.json | 1,068,114 | CTranslate2 词表；Git blob SHA-1 |

小文件的发布者只在此元数据中给出 Git 对象 ID，不冒称 SHA-256。对完整文件计算 `SHA1("blob "+十进制字节数+"\0"+原始字节)`；各 ID 见清单。清单本身的 SHA-256 固定在本地加载器。当前完成的是发行元数据核对，**未读取或校验尚未下载的实际文件**。

## 本机资源与离线边界

本次只读检查：macOS arm64，M5，24 GiB 统一内存；项目环境已有 faster-whisper 1.2.1、CTranslate2 4.9.1，CTranslate2 报告 CPU 支持 int8、int8_float32、float32。不需要 CUDA、Metal、新 Python 包或新模型服务。本实现固定 CPU/int8、4 个推理线程，调用时才加载。载入时可能同时存在 FP16 源文件的内存副本与内部转换/解码缓冲，不能把量化后的估计当峰值。**规划估计**为单独复听预留至少 8–12 GiB 可用内存；与选题模型并行时可能有内存压力，优先少量候选、串行运行。磁盘下载前要求五文件总量加至少 1 GiB 余量；正式目录与临时目录同卷原子改名，不复制第二份。

未测：large-v3 加载、峰值内存、速度、字幕准确率和物理断网验收。不能把 small 的用时套用或承诺实时。批准下载后，先在隔离数据目录用授权非敏感音频对照：记录同一片段两次读数、关键词/否定/数量/单位和时间匹配、是否给出了硬拒绝，另记耗时及峰值内存；听不准就不升级为首推。

## 仅在用户另行批准后准备

日常一键剪片不会调用下载脚本。准备程序是独立的 [手动下载工具](../../../scripts/prepare_hearing_large_v3.py)，仅接受上表版本的显式参数；只向 Hugging Face 和已列明的官方 CDN 发出匿名 HTTPS 下载请求（服务端可见 IP、文件路径和请求元数据），不读取账户、代理凭据、客户端历史、音视频或转写，不登录，不传素材。跳到新域名、字节数或指纹不符时停止，不换镜像；中断的正常异常路径清理本次临时目录。断电或强杀可能遗留未启用的 `.hearing-staging-*`；停掉准备进程、确认归属后再清理这份临时副本。

已获这**五个文件**的独立批准后，才可从项目根目录手动运行：

```sh
.local/environments/autoclip-b-2026-11-25/bin/python -B scripts/prepare_hearing_large_v3.py \
  --approve-revision edaa852ec7e145841d8ffdb056a99866b5f0a478
```

当次同意下载不等于对真实素材外发的同意。下载并验证后落在忽略目录 `.local/downloads/whisper-large-v3-ct2/`；已存在的目录（包括空目录）不会覆盖。默认仍是 small。不安装也能继续默认流程。全片校订中的“更多校听选项”只查文件种类与大小；文件齐全不代表模型已核验、已能运行。显式对照时本地审核器接受 `model_name='large-v3'`，每次加载前重新核验全部文件，要求确切文件集合、拒绝符号链接；把已验证的文件句柄、非空 tokenizer/preprocessor 字节传到运行时，不让运行时把缺少的 tokenizer 当作联网理由。缺包/损坏明确报错，不退回 small。

恢复：停止该次复听、选择默认 small。需要回收空间时，先确认该目录属于这份包，再移除**仅该目录**；不动原片、字幕、已批准权重、报告或其他项目。当前没有安装或卸载任何模型。
