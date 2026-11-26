# RV1126B 报告网关

面向小宇智联 RV1126B IPC50 的报告采集和识别录入程序。包括 Python 后端、Vue 管理网页和板端摄像头、USB HID 及报告采集组件。

## 填写动作

- 打开「识别录入 → 填写动作」。可按字段配置原文或无声调拼音，拼音支持连写和音节间空格。字母录入使用 Caps Lock 反馈校验，完成后恢复原状态。
- 「录入坐标确定」支持拖动定位和 1 像素微调。预览只移动鼠标，不点击、不填写；采用坐标后需要保存配置。设定屏幕宽高与实际目标一致，建议用另一台设备操作定位网页。

## 本地构建与测试

```sh
python3 -m pip install -r requirements.txt
PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_intake*.py'
cd portal/portal
npm ci
npm run build
```

板端部署前按 `config.example.yaml` 配置独立口令和实际服务地址。示例地址用于文档演示，不可直接用于部署。`scripts/install_rv1126b.py` 用于 RV1126B 安装；完整离线安装和相应打包测试还需要单独准备 ARM64 程序、模型、离线依赖、设备树等运行资源。

这个仓库保存源代码，不包含实机配置、运行数据、模型权重、私钥或生成的网页包。随源代码提供的 `pinyin.sqlite3` 是拼音查找词典，不含业务数据；可用 `pypinyin==0.50.0` 和 `scripts/build_pinyin_dictionary.py` 重新生成。
