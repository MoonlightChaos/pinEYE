# 全视之眼（PinEye）原理图与 BOM 复核报告

- **工程名称**：CUBE - CH32 开源桌面信息屏
- **规则版本**：v1
- **最终状态**：**FAIL**
- **检查统计**：总计 14 项 | 通过 12 项 | 失败 2 项 | 警告 0 项

## 设计规则覆盖范围

| 对象 | 规则涉及 / 总数 | 覆盖率 |
| --- | ---: | ---: |
| 物理引脚 | 16 / 538 | 3% |
| 网络 | 9 / 137 | 6.6% |
| BOM 位号 | 5 / 119 | 4.2% |

按名称识别、尚未声明规则的接口网络包括 D_RST、D_SWCLK、D_SWDIO、FL_CS、FL_MISO、FL_MOSI、I2C_SCL、I2C_SDA、LCD_BL、LCD_CS、LCD_RD、LCD_RS、LCD_RST、LCD_WR、MCU_SWCLK、MCU_SWDIO。

覆盖率统计显式规则涉及的对象。网络中任一端点被引用即计入。

## 异常与失败明细

| 状态 | 类别 | 规则名称 | 位号 | 引脚 | 预期值 | 实际值 |
| --- | --- | --- | --- | --- | --- | --- |
| FAIL | 引脚连接 | CH32V307 PE0 -> ESP8266 RXD | `U1 -> U14` | `97 (PE0) -> 11 (RXD)` | ESP_RXD | U1.97=ESP_RXD != U14.11=ESP_TXD |
| FAIL | 引脚连接 | CH32V307 PE1 -> ESP8266 TXD | `U1 -> U14` | `98 (PE1) -> 12 (TXD)` | ESP_TXD | U1.98=ESP_TXD != U14.12=ESP_RXD |

### 定位与修改建议

1. **[ch32_to_esp_rxd] CH32V307 PE0 -> ESP8266 RXD**（位号 `U1 -> U14`，引脚 `97 (PE0) -> 11 (RXD)`）
   - **预期**：ESP_RXD
   - **实际**：U1.97=ESP_RXD != U14.11=ESP_TXD
   - **建议**：两端未连接在同一网络（常见于串口 TX/RX 接反、错脚或网络标号拼写不一致）。
2. **[ch32_to_esp_txd] CH32V307 PE1 -> ESP8266 TXD**（位号 `U1 -> U14`，引脚 `98 (PE1) -> 12 (TXD)`）
   - **预期**：ESP_TXD
   - **实际**：U1.98=ESP_TXD != U14.12=ESP_RXD
   - **建议**：两端未连接在同一网络（常见于串口 TX/RX 接反、错脚或网络标号拼写不一致）。

## 全部检查项汇总

| 状态 | 类别 | 规则名称 | 位号 | 引脚 | 预期值 | 实际值 |
| --- | --- | --- | --- | --- | --- | --- |
| FAIL | 引脚连接 | CH32V307 PE0 -> ESP8266 RXD | `U1 -> U14` | `97 (PE0) -> 11 (RXD)` | ESP_RXD | U1.97=ESP_RXD != U14.11=ESP_TXD |
| FAIL | 引脚连接 | CH32V307 PE1 -> ESP8266 TXD | `U1 -> U14` | `98 (PE1) -> 12 (TXD)` | ESP_TXD | U1.98=ESP_TXD != U14.12=ESP_RXD |
| PASS | 引脚连接 | CH32V307 PE2 -> ESP8266 EN | `U1 -> U14` | `1 (PE2) -> 2 (EN)` | ESP_EN | net=ESP_EN |
| PASS | 引脚连接 | CH32V307 PA9(TX) -> R25 -> CH32V305 PB11(RX) [分段 1/2] | `U1 -> R25` | `68 (PA9) -> 2` | 同网连通 | net=MCU_TX |
| PASS | 引脚连接 | CH32V307 PA9(TX) -> R25 -> CH32V305 PB11(RX) [分段 2/2] | `R25 -> U12` | `1 -> 4 (PB11/UART3_RX/I2C2_SDA)` | 同网连通 | net=UART_RX |
| PASS | 引脚连接 | CH32V307 PA10(RX) -> R24 -> CH32V305 PB10(TX) [分段 1/2] | `U1 -> R24` | `69 (PA10) -> 2` | 同网连通 | net=MCU_RX |
| PASS | 引脚连接 | CH32V307 PA10(RX) -> R24 -> CH32V305 PB10(TX) [分段 2/2] | `R24 -> U12` | `1 -> 3 (PB10/UART3_TX/I2C2_SCL)` | 同网连通 | net=UART_TX |
| PASS | 网络隔离 | ESP8266 串口 TXD/RXD/EN 与电源/地相互隔离 | `U14, U14, U14, U1, U1` | `U14.11 (RXD), U14.12 (TXD), U14.2 (EN), U1.10 (VSS_5), U1.11 (VDD_5)` | 所有隔离信号网络互不重叠 | U14.11=ESP_TXD, U14.12=ESP_RXD, U14.2=ESP_EN, U1.10=GND, U1.11=3V3 |
| PASS | 网络隔离 | CH32V307 与 CH32V305 串口收发隔离 | `U1, U1, U12, U12` | `U1.68 (PA9), U1.69 (PA10), U12.3 (PB10/UART3_TX/I2C2_SCL), U12.4 (PB11/UART3_RX/I2C2_SDA)` | 所有隔离信号网络互不重叠 | U1.68=MCU_TX, U1.69=MCU_RX, U12.3=UART_TX, U12.4=UART_RX |
| PASS | BOM 用料 | 主控 CH32V307VCT6 料号与 LQFP-100 封装校验 | `U1` | `-` | 封装∈['LQFP-100_L14.0-W14.0-P0.50-LS16.0-BL']; 物料组合∈[(CH32V307VCT6, C2943979)] | MPN=CH32V307VCT6, 立创编号=C2943979, 封装=LQFP-100_L14.0-W14.0-P0.50-LS16.0-BL |
| PASS | BOM 用料 | 联网模组 ESP-WROOM-02D-N4 料号与封装校验（防同封装错料） | `U14` | `-` | 封装∈['WIFIM-SMD_19P-L18.0-W20.0-P1.50']; 物料组合∈[(ESP-WROOM-02D-N4, C529584)] | MPN=ESP-WROOM-02D-N4, 立创编号=C529584, 封装=WIFIM-SMD_19P-L18.0-W20.0-P1.50 |
| PASS | BOM 用料 | 协控 CH32V305FBP6 料号与 TSSOP-20 封装校验 | `U12` | `-` | 封装∈['TSSOP-20_L6.5-W4.4-P0.65-LS6.4-BL']; 物料组合∈[(CH32V305FBP6, C5123443)] | MPN=CH32V305FBP6, 立创编号=C5123443, 封装=TSSOP-20_L6.5-W4.4-P0.65-LS6.4-BL |
| PASS | BOM 用料 | SPI Flash MX25L3206EM2I-12G 料号与 SOP-8 封装校验 | `U11` | `-` | 封装∈['SOP-8_L5.3-W5.3-P1.27-LS8.0-BL']; 物料组合∈[(MX25L3206EM2I-12G, C415880)] | MPN=MX25L3206EM2I-12G, 立创编号=C415880, 封装=SOP-8_L5.3-W5.3-P1.27-LS8.0-BL |
| PASS | BOM 用料 | 电源/接口芯片 CH2003K 料号与 SOT-23-6 封装校验 | `U5` | `-` | 封装∈['SOT-23-6_L2.9-W1.6-P0.95-LS2.9-BL']; 物料组合∈[(CH2003K, C55031569)] | MPN=CH2003K, 立创编号=C55031569, 封装=SOT-23-6_L2.9-W1.6-P0.95-LS2.9-BL |
