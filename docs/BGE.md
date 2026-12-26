# XvPromptStudio 2.2.1 本地语义检索

默认由模型根据任务决定使用零个、一个或多个 Skill。土豆姐工程方法库单独授权，默认关闭。开启自动匹配时，本机在提交前根据需求预览相似候选。提交后所选服务仍会收到原文、候选目录及实际读取的资料。低相似度时也可能发送全部启用项的元数据。只启用愿意提供给模型的资料。

## 安装与更新

Windows x64 用户选 Full 即可。Lite 在智能优化页点击安装按钮，确认后从 Hugging Face 下载约 586 MB。也可将 BGE-M3-INT8.zip 解压至 EXE 所在目录，确保 models/bge-m3/model_int8.onnx 和 tokenizer.json 存在，重启生效。升级前关闭程序并备份 data。不要将个人 data 放进分发包。轻量版和完整版都无需另装 Python、CUDA 或 Ollama。

模型来自 [BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3)，采用 [onnx-community 的 INT8 转换](https://huggingface.co/onnx-community/bge-m3-ONNX/tree/25b9af8e87a38eb120cfe87125383677b9cd309e)，MIT 许可见 assets/BGE-LICENSE.txt。下载器和加载器都按 semantic.py 中固定的 SHA-256 校验。只支持这一对权重及分词器。更新模型需要同时更新程序中的版本和校验值。程序不会后台自动联网安装模型。

## 路由与回退

- 首次匹配非空需求时才开始加载，后台在 CPU 上使用 ONNX Runtime 编码。每个 Skill 索引名称与描述、标签及至多三条示例，单段截取前 192 tokens。使用首位向量归一化。在 data/semantic-index.sqlite3 缓存文档指纹和向量，不写入用户查询。优化历史另由原有历史功能管理。
- 各项取最高余弦相似度，叠加词面重合和平台匹配奖励。预览前三项，结果详情展示最多六项。排名只代表相关度。智能模式下最多 24 项时保留整个目录。超过 24 项、输入不超过 600 字符且首项相似度达到 0.54 时仅开放前六项。缺失、校验失败、索引更新或信心不足均回退完整目录。快速单轮保留本地规则，规则未命中且语义首项足够突出时才补选。
- 新增、停用或修改 Skill 后在下一次预览或请求时更新索引。关闭自动匹配可跳过检索。支持断网时用本地模型检索，最终生成是否联网取决于所选服务。

## 可复现实验

在项目根目录安装 requirements-build.txt 和 requirements-dev.txt。完整模型放到 models/bge-m3。另从 [Xenova/bge-small-zh-v1.5](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781) 下载 onnx/model_int8.onnx 与 tokenizer.json 到 models/small，运行 python tests/benchmark_semantic.py。Small 只参与测试，不随发行包提供。

本机一次 CPU 测试，40 个英文描述各 5 条中文短查询，共 200 条人工构造的单标签样例。Small 首选 128/200，前五 184/200。M3 首选 187/200，前五 200/200。M3 初始化约 1.33 秒，预热后查询和排序中位数 11.36 ms，P95 为 12.71 ms。这里采用混合排序，未计后台建库、界面和生成耗时。测试集与技能描述同源，未验证开放域准确率、多意图、真实用户满意度或生成成本。低分门槛只作工程启发式使用。

执行 python -m unittest discover -s tests、python tests/verify_invariants.py 和 node --test tests/local_route.test.cjs。真实模型测试需存在本地权重。使用 build/build_exe.ps1 构建轻量版，在其根目录增加 models/bge-m3 可转为完整版。执行 XvPromptStudio.exe --check-embedding，成功时进程返回 0。
