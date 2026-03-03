# AASS: Automatic Anal Servo System

**AI Agent赋能的全自动提肛舵机系统**

基于树莓派Pi 5的AI Agent赋能全自动提肛舵机系统（Automatic Anal Servo System, AASS），通过打卡时间自动计算工作时段，以固定间隔驱动舵机戳刺研究人员臀部，强制触发提肛反射。

## 硬件需求

- Raspberry Pi 5 (8GB RAM)
- MG996R 高扭矩数字舵机
- MCP3008 SPI ADC + FSR 402 压力传感器
- 3D打印ABS戳刺杆（末端半球形硅胶头）

## 依赖

```bash
pip install requests RPi.GPIO spidev
```

## 使用

```bash
python anal_servo_controller.py
```

## 引用

详见论文：*基于AI Agent赋能的全自动提肛舵机系统对平衡科研与生活的全面效益研究*，发表于S.H.I.T Journal。

## 许可

MIT License
