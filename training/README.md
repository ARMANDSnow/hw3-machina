# XJTU-SY 振动识别实验

**建议用途**　用一段轴承双通道振动判断它是否像试验的最后阶段。在机加工演示中，只触发复检提示。这个分数不代表故障概率、剩余小时或机床加工精度。不能用低分解除设备停机约束，也不能把老师样例中 M4 已经发生的超限说成模型提前预测的结果。

## 真实数据，教学标签

参考 [XJTU-SY 数据集说明](https://github.com/WangBiaoXJTU/xjtu-sy-bearing-datasets)。本次使用 [Kaggle 镜像 groltalt/xjtu-sy-mirror](https://www.kaggle.com/datasets/groltalt/xjtu-sy-mirror)。镜像含 8 只轴承共 1,555 条记录。Bearing2_3 只有 287 个文件，最大编号达 357，整组排除。剩余 1,268 个文件序号连续，每个文件为水平、垂直两通道各 32,768 点。镜像不代表完整公开数据集。文件摘要和逐轴承统计在 [metrics.json](metrics.json)。

离线按文件的数字顺序，把每只轴承序号大于 ⌊0.8 × 文件数⌋ 的记录标为“试验末段”。该定义是教学代理标签，不能解释成工程故障阈值。推理只看当前振动，模型输入没有轴承编号、文件名、时间、总长度或未来信息。

| 用途 | 轴承 | 记录数 |
|---|---|---:|
| 训练与特征标准化 | 1_2、1_3、1_5、2_1 | 862 |
| 选择卷积模型的停止轮次 | 1_4 | 122 |
| 测试 | 1_1、2_2 | 284 |

## M4 Pro 本机 CPU 实测

三个主模型使用同一分组和 0.5 分数阈值。AUC 越高，末段记录排在非末段前面的能力越好。宏 F1 对两类识别质量等权平均。召回数与误报数分母分别为 58 条末段和 226 条非末段。

| 模型 | 测试 AUC | 测试宏 F1 | 末段召回 | 误报 | 验证宏 F1 |
|---|---:|---:|---:|---:|---:|
| 手工特征 + 逻辑回归 | 0.829 | 0.635 | 50/58 | 85/226 | 0.483 |
| 一维卷积教师 | 0.946 | 0.740 | 58/58 | 64/226 | 0.632 |
| 蒸馏学生 | 0.883 | 0.592 | 57/58 | 110/226 | 0.483 |
| 初版学生，教师软标签也加类别权重 | 0.890 | 0.543 | 58/58 | 127/226 | 0.483 |

教师从每条记录等距取 8 个连续的 1,024 点双通道波形块，先去均值并用 asinh 压缩尖峰，再用三层一维卷积提取变化模式。训练 24 轮，按验证损失选择第 14 轮。逻辑回归和学生都用两通道的均方根、绝对峰值、峭度、差分均方根，共 8 项。基线学习末段标签，蒸馏学生同时学习标签与教师对训练记录的评分，两个损失各占一半。首轮查看结果后发现教师已做类别加权，后续移除软标签上的二次加权，原版结果一并保留。该修订是探索性比较，未另留新的盲测集。

**局限**　蒸馏提高了相对基线的排序能力和末段召回，但固定阈值下增加误报，宏 F1 下降。尤其在验证轴承上，学生仅识别 1/25 条末段记录，泛化明显不稳定。两只测试轴承的相邻观测具有相关性，不宜把 284 条记录当作 284 次独立试验。教师作为效果对照，学生用来演示无依赖部署和“复检”工作流。后续应补全更多独立轴承，按工况整组轮换测试，再收集机床实测精度标签。

## 推理与复现

在 hw3 下运行以下命令。推理和单元测试只需 Python 标准库。[examples.json](examples.json) 使用留出轴承 Bearing1_1 的首条和末条记录，分数分别为 0.228 和 0.940。导出模型对全部 1,268 条记录与 PyTorch 学生的最大分数误差约 2.14 × 10⁻⁷。

~~~python
import json
from pathlib import Path
from training.inference import predict_risk

sample = json.loads(Path("training/examples.json").read_text())
model = json.loads(Path("training/model.json").read_text())
print(predict_risk(sample["late"]["features"], model))
~~~

使用本地缓存可跳过预处理。完整复现需先取得上述镜像并保存到 data/raw/xjtu.zip。训练环境使用 Python 3.12、PyTorch 2.16.0、NumPy 2.5.5、pandas 3.1.2、scikit-learn 1.10.0。不同平台和版本可能产生数值差异。

~~~sh
python -m unittest discover -s tests -p test_training.py -v
python -m pip install numpy pandas torch scikit-learn
python -m training.prepare
python -m training.train --device cpu --dest data/cache/reproduction
~~~

### Google Colab 入口

打开 [Colab.ipynb](Colab.ipynb)，在 Colab 选择 GPU 运行时。按第一格提示上传 data/cache/machina-training.zip，按序运行即可下载结果。此包包含所需代码和已切分的信号缓存。若需重建，在 hw3 运行下方命令。可选多个种子观察初始化波动。此次只在本地 CPU 上完成实际训练，未连接 Google 账户，未验证 GPU 运行结果。

~~~sh
zip -q data/cache/machina-training.zip training/__init__.py training/prepare.py training/inference.py training/train.py data/cache/xjtu.npz
~~~

## 补充实验 · 每次换一只测试轴承

初始划分的测试集只有两只轴承。为检查结果对样本选择的敏感性，固定种子 101、24 轮及阈值 0.5，按编号轮换测试轴承，循环取下一只作验证，其余 5 只作训练。标准化和模型训练在每折独立重做。每只轴承恰好测试一次。以下为 M4 Pro 本机结果，先在各只轴承上计算指标，再等权平均。[逐折明细](cross-validation.json)

| 模型 | 平均宏 F1 | 平均末段召回 | 平均 AUC |
|---|---:|---:|---:|
| 逻辑回归 | 0.662 | 0.661 | 0.766 |
| 一维卷积教师 | 0.598 | 0.668 | 0.799 |
| 蒸馏学生 | 0.649 | 0.693 | 0.799 |

固定分组中卷积模型的宏 F1 优势没有稳定延续到其他轴承。三个模型在 Bearing1_4 上都只召回了 4% 的末段记录。模型的排序表现与选定阈值下的分类质量要分开看。该实验同时改变了训练集规模和分组，主要用于检查结论是否稳健。原训练集已参与方法选择，不能把新增的七折结果当成一份全新盲测。暂不据此改变教学阈值或自动停机。

复现命令为 `python -m training.cross_validate --device cpu`。各折参数和汇总保存在 data/cache/rotation 下，不覆盖平台模型。

## Colab GPU 实测

在 Tesla T4 上使用同一份缓存和划分，以种子 101 训练 24 轮。PyTorch 2.14.1+cu130，CUDA 运行。卷积教师按验证损失选择第 2 轮的参数。Mac 此前选中第 14 轮。即使种子一致，不同设备和框架版本也不能保证得到相同参数。不能只把两次的差异归因于 GPU。

| 模型 | 测试宏 F1 | 测试 AUC | 末段召回数 | 误报 |
|---|---:|---:|---:|---:|
| 手工特征 + 逻辑回归 | 0.6351 | 0.8289 | 50/58 | 85/226 |
| 卷积教师 | 0.6634 | 0.9143 | 58/58 | 88/226 |
| 蒸馏学生 | 0.6111 | 0.8698 | 58/58 | 105/226 |

核对云端下载文件中的源数据摘要、轴承划分、种子与轮数，均与本地固定划分实验一致。用纯 Python 读取 GPU 训练的学生权重，重算 284 条留出记录，混淆矩阵为 [[121,105],[0,58]]，与云端一致。此结果证明权重可迁移。因误报率仍高，保留本地已验收权重作为 IST 演示版本，云端权重另存，不依据测试集选择部署版本。

[Colab 指标](colab-result/metrics.json) · [GPU 学生权重](colab-result/model.json) · [GPU 样例](colab-result/examples.json) · [下载原包](colab-result/machina-results.zip)。已释放本次 T4 运行时。
