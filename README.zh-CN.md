# UAH · v0.6.0-alpha

**Development Paused — Open for Community Contributions**

[English](README.md) · [安装运行](docs/RUN.md) · [实现清单](docs/STATUS.md) · [实机与失败记录](docs/EXPERIMENTS.md)

UAH 希望让不懂技术的人也能用日常中文说明问题，由树莓派上的助手查找依据、解释下一步，并把决定权留给用户。原开发排期已取消。这个公开快照供学习研究和社区接续使用。

比如你说“又打不出来了”，助手会先问是哪台打印机。模拟查询明确报告缺纸时，它可以建议检查纸盒。查询超时时，它只能说明没有拿到结果。两种情况都能在普通电脑上重放，无需树莓派、打印机、模型或账户。

按[运行说明](docs/RUN.md)准备好环境后，在仓库根目录执行以下命令。

```sh
cd pi-agent
python -X utf8 -m uah.demo normal
python -X utf8 -m uah.demo timeout
```

**实际边界**　原型可以登记本机设备、读系统状态、操作虚拟灯。中文引导、候选计划和模型选择用合成案例演示。树莓派上单独测试过两个本地模型，但各自的 20 道新题都没有产生格式合格的讲解。最终提示由规则提供。真实打印机诊断、云端接入、自动控制均未验收。

阅读[架构](docs/ARCHITECTURE.md)可以从一句话追到生成答复的位置。[原设计公开节选](docs/PLAN.zh-CN.md)保留当初的目标和图示，[现状与方向](docs/STATUS.md)标明实现边界。私人控制台、部署脚本、原始记录、数据库和模型文件均未打包。Linux 登记功能会记录本机资料，使用前请读[安全说明](SECURITY.md)。

[参与研究](CONTRIBUTING.md) · [MIT 许可](LICENSE) · [依赖说明](docs/DEPENDENCIES.md)
