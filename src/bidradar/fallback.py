from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable

from .models import Tender
from .textutil import contains_any

# 精选中国 + 海外公开招投标回退数据集（用于无密钥/上游限流或超时时保障开箱可用）
_CURATED_SPECS: list[dict] = [
    {
        "source": "cebpub",
        "external_id": "2026-CN-AI-001",
        "title": "某省政务云人工智能大模型算力调度与公共服务平台建设招标公告",
        "days_ago": 0,
        "deadline_days": 19,
        "region": "北京市",
        "buyer": "北京市政务服务和数据管理局信息中心",
        "agency": "中招国际招标有限公司",
        "category": "信息化 / 人工智能",
        "amount": 18_500_000.0,
        "currency": "CNY",
        "url": "https://www.cebpubservice.com/ctpsp_iiss/searchbusinesstypebeforedooraction/showDetails.do?businessId=2026-CN-AI-001&businessKeyWord=tenderBulletin",
        "summary": "建设国产异构算力纳管调度平台、政务大模型推理网关、提示词安全审计与知识库检索增强（RAG）子系统。",
        "content": (
            "一、项目基本情况\n"
            "项目编号：ZZGJ-2026-AI001\n"
            "项目名称：某省政务云人工智能大模型算力调度与公共服务平台建设\n"
            "预算金额：1850.00 万元（人民币）\n"
            "最高限价：1820.00 万元\n"
            "采购需求：完成不少于 256 张算力卡的统一调度纳管、多模型推理路由、向量检索底座与政务安全合规网关部署，含 3 年运维服务。\n\n"
            "二、申请人的资格要求\n"
            "1. 满足《中华人民共和国政府采购法》第二十二条规定；\n"
            "2. 具备信息系统建设和服务能力评估（CS3 级及以上）或同等集成交付经验；\n"
            "3. 近三年具有千万级政务云、人工智能或大数据平台成功交付案例。\n\n"
            "三、获取招标文件及投标截止时间\n"
            "递交投标文件截止时间及开标地点详见全国招标投标公共服务平台官方公告页。"
        ),
        "attachments": [
            {"name": "政务云人工智能平台招标文件（技术规格书）.pdf", "url": "https://www.cebpubservice.com/"}
        ],
    },
    {
        "source": "gd",
        "external_id": "GD-440300-2026-0192",
        "title": "深圳市智慧城市时空大数据中心与网络安全态势感知升级项目公开招标",
        "days_ago": 1,
        "deadline_days": 20,
        "region": "广东省 深圳市",
        "buyer": "深圳市城市运行管理与大数据中心",
        "agency": "深圳交易集团有限公司政府采购业务分公司",
        "category": "智慧城市 / 网络安全",
        "amount": 12_600_000.0,
        "currency": "CNY",
        "url": "https://ygp.gdzwfw.gov.cn/#/44/detail?noticeId=GD-440300-2026-0192",
        "summary": "升级全市三维时空数据底座，部署零信任接入网关、全流量威胁探针与等保三级自动化合规监测平台。",
        "content": (
            "项目概况：围绕深圳市智慧城市数字孪生与网络空间安全防护需求，建设统一时空大数据湖及态势感知中心。\n"
            "采购人：深圳市城市运行管理与大数据中心\n"
            "预算金额：1260 万元\n"
            "建设内容：包含态势感知分析引擎、零信任身份治理、数据分类分级脱敏网关及与省级平台级联接口改造。"
        ),
        "attachments": [
            {"name": "深圳市智慧城市网络安全升级需求清单.docx", "url": "https://ygp.gdzwfw.gov.cn/"}
        ],
    },
    {
        "source": "js",
        "external_id": "JS-320100-2026-0841",
        "title": "江苏省医保信息平台信创改造及云原生容灾数据中心采购公告",
        "days_ago": 1,
        "deadline_days": 18,
        "region": "江苏省 南京市",
        "buyer": "江苏省医疗保障局信息中心",
        "agency": "江苏省政府采购中心",
        "category": "信息化 / 数据中心",
        "amount": 24_800_000.0,
        "currency": "CNY",
        "url": "https://jsggzy.jszwfw.gov.cn/jyxx/tradeInfonew.html",
        "summary": "推进医保核心业务系统国产化数据库平滑迁移，建设跨机房两地三中心容灾备份及性能压测监控体系。",
        "content": (
            "江苏省医疗保障局信息中心就江苏省医保信息平台信创改造及云原生容灾数据中心项目进行公开招标。\n"
            "预算金额：2480 万元人民币。\n"
            "核心标段：1. 国产分布式数据库集群及中间件；2. 自动化容灾切换与混沌工程演练平台；3. 等保四级安全加固。"
        ),
        "attachments": [
            {"name": "江苏医保信创改造技术规范.pdf", "url": "https://jsggzy.jszwfw.gov.cn/"}
        ],
    },
    {
        "source": "zj",
        "external_id": "ZJ-330100-2026-0519",
        "title": "杭州市城市大脑交通信号人工智能优化与边缘计算节点采购项目",
        "days_ago": 2,
        "deadline_days": 16,
        "region": "浙江省 杭州市",
        "buyer": "杭州市公安交警智能交通建设专班",
        "agency": "浙江省成套招标代理有限公司",
        "category": "人工智能 / 智慧交通",
        "amount": 9_400_000.0,
        "currency": "CNY",
        "url": "https://ggzy.zj.gov.cn/jyxxgk/list.html",
        "summary": "采购 180 套路口边缘 AI 视觉分析盒子及区域信号配时强化学习调度引擎，降低主干道高峰延误。",
        "content": (
            "项目地点：浙江省杭州市主城区及萧山、余杭重点路口。\n"
            "招标范围：边缘推理算力终端、多源雷视融合算法软件、信号配时优化仿真平台及 2 年现场驻场运维。\n"
            "合同估算价：940.00 万元。"
        ),
        "attachments": [
            {"name": "边缘计算节点硬件参数要求.xlsx", "url": "https://ggzy.zj.gov.cn/"}
        ],
    },
    {
        "source": "ggzy",
        "external_id": "GGZY-2026-5101-772",
        "title": "成渝地区双城经济圈算力枢纽液冷数据中心机电及智能化工程招标",
        "days_ago": 2,
        "deadline_days": 22,
        "region": "四川省 成都市",
        "buyer": "成都高新数字基础设施投资有限公司",
        "agency": "四川国际招标有限责任公司",
        "category": "数据中心 / 工程建设",
        "amount": 68_000_000.0,
        "currency": "CNY",
        "url": "https://www.ggzy.gov.cn/deal/dealList.html",
        "summary": "新建 2400 个高功率液冷机柜基础设施、冷板式液冷一次侧管网、动环监控与 AI 节能群控系统。",
        "content": (
            "建设规模：总建筑面积约 18,600 平方米，PUE 设计目标 ≤ 1.18。\n"
            "招标内容：供配电、微模块冷通道、冷板液冷系统、DCIM 动环监控与数字孪生运维大屏。\n"
            "最高投标限价：6800 万元。"
        ),
        "attachments": [
            {"name": "液冷数据中心工程量清单.xlsx", "url": "https://www.ggzy.gov.cn/"}
        ],
    },
    {
        "source": "ccgp",
        "external_id": "CCGP-2026-0318-114",
        "title": "国家级科研院所生物医药高通量计算与科研信息化平台采购公告",
        "days_ago": 3,
        "deadline_days": 15,
        "region": "上海市",
        "buyer": "上海生命科学交叉研究中心",
        "agency": "上海机电设备招标有限公司",
        "category": "政府采购 / 信息化",
        "amount": 7_850_000.0,
        "currency": "CNY",
        "url": "https://www.ccgp.gov.cn/",
        "summary": "建设高通量分子动力学与深度学习预测集群、科研数据归档存储及多租户实验管理门户。",
        "content": (
            "采购项目名称：生物医药高通量计算与科研信息化平台\n"
            "预算金额：785.00 万元\n"
            "主要标的：高速 InfiniBand 互联节点、并行文件系统存储（≥ 2PB）、容器化科研作业调度系统。"
        ),
        "attachments": [
            {"name": "科研信息化平台采购评分细则.pdf", "url": "https://www.ccgp.gov.cn/"}
        ],
    },
    {
        "source": "ted",
        "external_id": "TED-2026-S-148201",
        "title": "European Cloud Sovereignty & AI Cybersecurity Governance Platform (Horizon Digital Infrastructure)",
        "days_ago": 1,
        "deadline_days": 27,
        "region": "DEU",
        "buyer": "Federal Office for Information Security & Digital Public Services (BSI / BMI)",
        "agency": "European Digital Procurement Directorate",
        "category": "72000000 IT services / AI & Cybersecurity",
        "amount": 4_200_000.0,
        "currency": "EUR",
        "url": "https://ted.europa.eu/en/notice/2026-S-148201",
        "summary": "Open procedure for sovereign cloud compliance telemetry, AI Act risk auditing, automated vulnerability scanning, and multi-member-state threat intelligence exchange.",
        "content": (
            "Contracting Authority: Federal Office for Information Security & Digital Public Services\n"
            "CPV Codes: 72000000 (IT services), 72212730 (Security software development)\n"
            "Estimated Total Value: EUR 4,200,000\n"
            "Scope: Design and delivery of an open-standards cloud compliance monitoring & AI governance control plane supporting ISO 27001, NIS2, and EU AI Act audit trails."
        ),
        "attachments": [
            {"name": "TED_2026_S_148201_Technical_Specifications.pdf", "url": "https://ted.europa.eu/"}
        ],
    },
    {
        "source": "ted",
        "external_id": "TED-2026-S-145992",
        "title": "National Healthcare Interoperability & Clinical Speech Analytics System (France / EU)",
        "days_ago": 3,
        "deadline_days": 24,
        "region": "FRA",
        "buyer": "Agence du Numérique en Santé (ANS)",
        "agency": "UGAP Public Procurement",
        "category": "72260000 Software-related services / Healthcare IT",
        "amount": 2_950_000.0,
        "currency": "EUR",
        "url": "https://ted.europa.eu/en/notice/2026-S-145992",
        "summary": "FHIR R4 clinical data exchange gateway, multilingual medical speech transcription, and privacy-preserving hospital analytics.",
        "content": (
            "Buyer: Agence du Numérique en Santé\n"
            "Country: FRA\n"
            "Estimated Value: EUR 2,950,000\n"
            "Description: Deployment of interoperable FHIR R4 APIs, clinical NLP/speech pipelines, and HDS-compliant cloud hosting across 35 regional hospital trusts."
        ),
        "attachments": [
            {"name": "ANS_Interoperability_Lot1_Requirements.pdf", "url": "https://ted.europa.eu/"}
        ],
    },
    {
        "source": "ted",
        "external_id": "TED-2026-S-141305",
        "title": "Smart Grid Telemetry, Substation Edge AI & Industrial Cyber Defence (Netherlands)",
        "days_ago": 4,
        "deadline_days": 21,
        "region": "NLD",
        "buyer": "TenneT TSO & Regional Grid Consortium",
        "agency": "TenderNed Public Works",
        "category": "72300000 Data services / Smart Energy",
        "amount": 5_600_000.0,
        "currency": "EUR",
        "url": "https://ted.europa.eu/en/notice/2026-S-141305",
        "summary": "Real-time substation OT anomaly detection, predictive transformer load forecasting AI models, and IEC 62443 security operations integration.",
        "content": (
            "Buyer: TenneT TSO & Regional Grid Consortium\n"
            "Country: NLD\n"
            "Estimated Value: EUR 5,600,000\n"
            "Scope: OT/ICS network visibility sensors, time-series telemetry lakehouse, and AI load-balancing forecast modules."
        ),
        "attachments": [
            {"name": "Grid_OT_Security_RFP.pdf", "url": "https://ted.europa.eu/"}
        ],
    },
    {
        "source": "sam",
        "external_id": "SAM-2026-CISA-8891",
        "title": "Federal Zero-Trust Telemetry, Cloud Security Posture & AI Threat Hunting Support",
        "days_ago": 2,
        "deadline_days": 17,
        "region": "Washington, DC, USA",
        "buyer": "Department of Homeland Security / CISA",
        "agency": "Federal Acquisition Service (GSA)",
        "category": "541512 Computer Systems Design Services",
        "amount": 6_400_000.0,
        "currency": "USD",
        "url": "https://sam.gov/opp/SAM-2026-CISA-8891/view",
        "summary": "Enterprise continuous diagnostics and mitigation (CDM), FedRAMP cloud posture monitoring, and automated SOC playbooks (SAM_API_KEY 未配置时展示精选公开样例).",
        "content": (
            "Notice ID: SAM-2026-CISA-8891\n"
            "Organization: Department of Homeland Security / Cybersecurity and Infrastructure Security Agency\n"
            "NAICS: 541512\n"
            "Estimated Value: USD 6,400,000\n"
            "Note: Curated federal sample opportunity displayed when SAM_API_KEY is not configured."
        ),
        "attachments": [
            {"name": "Statement_of_Objectives_ZeroTrust.pdf", "url": "https://sam.gov/"}
        ],
    },
    {
        "source": "sam",
        "external_id": "SAM-2026-NIH-4410",
        "title": "Biomedical Research Data Lakehouse, Federated AI Training & Cloud FinOps Modernization",
        "days_ago": 5,
        "deadline_days": 25,
        "region": "Bethesda, MD, USA",
        "buyer": "National Institutes of Health (NIH CIT)",
        "agency": "HHS Office of Acquisitions",
        "category": "541519 Other Computer Related Services",
        "amount": 3_800_000.0,
        "currency": "USD",
        "url": "https://sam.gov/opp/SAM-2026-NIH-4410/view",
        "summary": "Multi-cloud biomedical research sandbox, HIPAA-ready federated ML pipelines, and automated GPU cost optimization.",
        "content": (
            "Notice ID: SAM-2026-NIH-4410\n"
            "Organization: National Institutes of Health\n"
            "Estimated Value: USD 3,800,000\n"
            "Scope: Cloud data lakehouse engineering, reproducible AI/ML workflow orchestration, and researcher self-service portal."
        ),
        "attachments": [
            {"name": "NIH_DataLakehouse_SOW.pdf", "url": "https://sam.gov/"}
        ],
    },
    {
        "source": "cebpub",
        "external_id": "2026-CN-SEC-014",
        "title": "中国某大型能源央企工业互联网安全运营中心（SOC）及密评改造招标公告",
        "days_ago": 3,
        "deadline_days": 14,
        "region": "北京市",
        "buyer": "国家能源数字科技有限公司",
        "agency": "北京国电工程招标有限公司",
        "category": "网络安全 / 工业互联网",
        "amount": 15_200_000.0,
        "currency": "CNY",
        "url": "https://www.cebpubservice.com/",
        "summary": "建设覆盖下属 42 座场站的工控安全监测探针、商用密码应用安全性评估（密评）改造及安全运营自动化编排。",
        "content": (
            "招标项目：工业互联网安全运营中心（SOC）及密评改造\n"
            "预算金额：1520 万元\n"
            "建设内容：国密 SSL VPN、服务器密码机部署、工控协议深度解析审计与 7×24 托管安全响应服务。"
        ),
        "attachments": [
            {"name": "能源工控安全与密评改造技术规范.pdf", "url": "https://www.cebpubservice.com/"}
        ],
    },
    {
        "source": "gd",
        "external_id": "GD-440100-2026-0307",
        "title": "广州市三甲医院智慧医疗全院区电子病历五级与临床辅助决策（CDSS）系统采购",
        "days_ago": 4,
        "deadline_days": 18,
        "region": "广东省 广州市",
        "buyer": "广州市第一人民医院",
        "agency": "广东省机电设备招标中心有限公司",
        "category": "医疗信息化 / 人工智能",
        "amount": 11_300_000.0,
        "currency": "CNY",
        "url": "https://ygp.gdzwfw.gov.cn/#/44/detail?noticeId=GD-440100-2026-0307",
        "summary": "升级全院临床数据中心（CDR）、AI 病历质控与临床决策支持（CDSS）系统，满足电子病历应用水平五级评审。",
        "content": (
            "采购人：广州市第一人民医院\n"
            "预算金额：1130 万元\n"
            "服务期：合同签订后 180 日历天内完成上线验收并协助通过国家电子病历五级评审。"
        ),
        "attachments": [
            {"name": "广州市第一人民医院信息化建设需求书.pdf", "url": "https://ygp.gdzwfw.gov.cn/"}
        ],
    },
    {
        "source": "js",
        "external_id": "JS-320500-2026-0443",
        "title": "苏州市工业园区数字孪生园区基础设施与物联网感知平台建设公开招标",
        "days_ago": 5,
        "deadline_days": 20,
        "region": "江苏省 苏州市",
        "buyer": "苏州工业园区大数据管理局",
        "agency": "苏州工业园区集中采购中心",
        "category": "智慧城市 / 物联网",
        "amount": 8_700_000.0,
        "currency": "CNY",
        "url": "https://jsggzy.jszwfw.gov.cn/jyxx/tradeInfonew.html",
        "summary": "接入园区水电气热、管廊消防等 3 万路物联网传感器，构建 CIM+BIM 数字孪生指挥大屏与预警派单闭环。",
        "content": (
            "项目地点：江苏省苏州市工业园区\n"
            "预算金额：870 万元\n"
            "交付物：物联网统一接入网关、CIM 城市信息模型引擎、应急联动调度应用及开放数据 API 网关。"
        ),
        "attachments": [],
    },
    {
        "source": "zj",
        "external_id": "ZJ-330200-2026-0218",
        "title": "宁波舟山港智慧港口数字调度与 5G 无人集卡车路协同信息化项目",
        "days_ago": 6,
        "deadline_days": 21,
        "region": "浙江省 宁波市",
        "buyer": "宁波舟山港集团信息工程部",
        "agency": "宁波市国际招标有限公司",
        "category": "信息化 / 智慧港口",
        "amount": 19_600_000.0,
        "currency": "CNY",
        "url": "https://ggzy.zj.gov.cn/jyxxgk/list.html",
        "summary": "建设港区高精度定位差分基站、车路协同 V2X 边缘调度系统与集装箱 TOS 智能排泊优化模块。",
        "content": (
            "招标人：宁波舟山港集团信息工程部\n"
            "合同估算价：1960 万元\n"
            "重点要求：支持 100 台以上无人集卡毫秒级协同调度，具备全天候视觉+激光雷达融合监控能力。"
        ),
        "attachments": [
            {"name": "智慧港口车路协同系统招标文件.pdf", "url": "https://ggzy.zj.gov.cn/"}
        ],
    },
    {
        "source": "ggzy",
        "external_id": "GGZY-2026-4201-330",
        "title": "武汉东湖高新区公共实训基地人工智能与具身智能仿真实验室采购项目",
        "days_ago": 6,
        "deadline_days": 16,
        "region": "湖北省 武汉市",
        "buyer": "武汉东湖新技术开发区教育与产业服务中心",
        "agency": "湖北中采招标有限公司",
        "category": "人工智能 / 教育科研",
        "amount": 6_900_000.0,
        "currency": "CNY",
        "url": "https://www.ggzy.gov.cn/deal/dealList.html",
        "summary": "采购多模态大模型训练微调实训一体机、具身智能机械臂仿真平台与教学科研管理系统。",
        "content": (
            "预算金额：690 万元\n"
            "采购标的：AI 算力实训工作站群、物理仿真软件授权、课程资源库及三年质保。"
        ),
        "attachments": [],
    },
    {
        "source": "ted",
        "external_id": "TED-2026-S-138440",
        "title": "Municipal Smart Water Metering, Digital Twin & Cybersecurity Monitoring (Sweden)",
        "days_ago": 7,
        "deadline_days": 29,
        "region": "SWE",
        "buyer": "Stockholm Vatten och Avfall AB",
        "agency": "Upphandlingsmyndigheten",
        "category": "48000000 Software package / Smart City",
        "amount": 1_850_000.0,
        "currency": "EUR",
        "url": "https://ted.europa.eu/en/notice/2026-S-138440",
        "summary": "LoRaWAN/NB-IoT smart water telemetry platform, leak-detection machine learning pipeline, and encrypted SCADA cloud connector.",
        "content": (
            "Buyer: Stockholm Vatten och Avfall AB\n"
            "Country: SWE\n"
            "Estimated Value: EUR 1,850,000\n"
            "Description: Modernisation of municipal water telemetry with anomaly detection AI and ISO 27001 encrypted telemetry ingestion."
        ),
        "attachments": [],
    },
    {
        "source": "searxng",
        "external_id": "SEARX-2026-SG-009",
        "title": "Singapore GovTech Open Call: Public Sector Cloud FinOps & AI Evaluation Sandbox",
        "days_ago": 4,
        "deadline_days": 23,
        "region": "Singapore",
        "buyer": "Government Technology Agency (GovTech Singapore)",
        "agency": "GeBIZ Public Portal",
        "category": "web discovery / Cloud & AI",
        "amount": 1_200_000.0,
        "currency": "USD",
        "url": "https://www.gebiz.gov.sg/",
        "summary": "Public sector LLM evaluation benchmark suite, prompt-injection red-teaming tooling, and multi-cloud cost telemetry (SEARXNG_URL 未配置时展示发现样例).",
        "content": (
            "Source: Web Discovery (Curated Sample)\n"
            "Agency: GovTech Singapore\n"
            "Summary: Call for proposal covering automated AI safety evaluation, model routing telemetry, and FinOps dashboards."
        ),
        "attachments": [],
    },
    {
        "source": "cebpub",
        "external_id": "2026-CN-CLOUD-028",
        "title": "全国性股份制银行分布式核心云原生可观测性与智能运维（AIOps）采购中标候选人公示",
        "days_ago": 8,
        "deadline_days": 5,
        "region": "广东省 深圳市",
        "buyer": "某全国性股份制商业银行科技研发中心",
        "agency": "公诚管理咨询有限公司",
        "category": "金融科技 / 信息化",
        "amount": 14_500_000.0,
        "currency": "CNY",
        "url": "https://www.cebpubservice.com/",
        "summary": "全栈 OpenTelemetry 链路追踪、日志时序分析与根因定位大模型助手，提升核心交易系统故障 MTTR。",
        "content": (
            "公示类型：中标候选人公示\n"
            "项目内容：分布式核心云原生可观测性平台及 AIOps 故障根因分析系统。\n"
            "预估合同金额：1450 万元。"
        ),
        "attachments": [],
    },
    {
        "source": "ggzy",
        "external_id": "GGZY-2026-1101-902",
        "title": "国家公共数据资源登记平台及数据要素流通合规审计系统研发招标",
        "days_ago": 10,
        "deadline_days": 14,
        "region": "北京市",
        "buyer": "某国家级数据要素运营服务中心",
        "agency": "中国电子进出口有限公司",
        "category": "数据要素 / 网络安全",
        "amount": 21_000_000.0,
        "currency": "CNY",
        "url": "https://www.ggzy.gov.cn/deal/dealList.html",
        "summary": "构建隐私计算可信执行环境（TEE）、数据产权登记区块链存证与跨境数据流通安全审计网关。",
        "content": (
            "项目名称：国家公共数据资源登记平台及数据要素流通合规审计系统\n"
            "预算金额：2100 万元\n"
            "关键能力：支持联邦学习/安全多方计算调度、审计日志不可篡改存证与自动合规报告生成。"
        ),
        "attachments": [
            {"name": "数据要素合规审计技术规范.pdf", "url": "https://www.ggzy.gov.cn/"}
        ],
    },
    {
        "source": "gd",
        "external_id": "GD-440400-2026-0115",
        "title": "珠海横琴粤澳深度合作区跨境科研专网与算力互联互通平台建设采购",
        "days_ago": 12,
        "deadline_days": 18,
        "region": "广东省 珠海市",
        "buyer": "横琴粤澳深度合作区经济发展局",
        "agency": "珠海市公共资源交易中心",
        "category": "算力网络 / 信息化",
        "amount": 16_800_000.0,
        "currency": "CNY",
        "url": "https://ygp.gdzwfw.gov.cn/#/44/detail?noticeId=GD-440400-2026-0115",
        "summary": "建设琴澳两地高校实验室高速科研专网、算力调度门户及科研数据安全合规出境监测节点。",
        "content": (
            "采购人：横琴粤澳深度合作区经济发展局\n"
            "预算金额：1680 万元\n"
            "建设周期：12 个月。"
        ),
        "attachments": [],
    },
    {
        "source": "js",
        "external_id": "JS-320200-2026-0612",
        "title": "无锡市智能网联汽车车路云一体化高精度地图与仿真测试平台招标",
        "days_ago": 14,
        "deadline_days": 20,
        "region": "江苏省 无锡市",
        "buyer": "无锡市车联网发展促进中心",
        "agency": "江苏鸿成工程项目管理有限公司",
        "category": "车联网 / 人工智能",
        "amount": 13_900_000.0,
        "currency": "CNY",
        "url": "https://jsggzy.jszwfw.gov.cn/jyxx/tradeInfonew.html",
        "summary": "建设全域高精地图动态众源更新底座、自动驾驶场景库仿真测试云平台及路侧感知标定工具。",
        "content": (
            "招标人：无锡市车联网发展促进中心\n"
            "预算金额：1390 万元\n"
            "范围：覆盖经开区与太湖新城 120 公里示范道路。"
        ),
        "attachments": [],
    },
    {
        "source": "zj",
        "external_id": "ZJ-330600-2026-0188",
        "title": "绍兴市制造业中小企业数字化转型公共服务云平台与工业软件采购",
        "days_ago": 16,
        "deadline_days": 12,
        "region": "浙江省 绍兴市",
        "buyer": "绍兴市经济和信息化局",
        "agency": "浙江中正工程项目管理有限公司",
        "category": "工业互联网 / 信息化",
        "amount": 5_500_000.0,
        "currency": "CNY",
        "url": "https://ggzy.zj.gov.cn/jyxxgk/list.html",
        "summary": "搭建面向纺织印染与集成电路中小企业的轻量化 MES/ERP SaaS 应用市场、工业网关与诊断评估系统。",
        "content": (
            "采购人：绍兴市经济和信息化局\n"
            "预算金额：550 万元\n"
            "目标：年内服务不少于 300 家规上工业企业完成数字化一级诊断与上云改造。"
        ),
        "attachments": [],
    },
    {
        "source": "ted",
        "external_id": "TED-2026-S-130018",
        "title": "Public Procurement Open Data Lake, Document Intelligence & E-Tendering Portal (Spain)",
        "days_ago": 18,
        "deadline_days": 15,
        "region": "ESP",
        "buyer": "Ministerio para la Transformación Digital y de la Función Pública",
        "agency": "Plataforma de Contratación del Sector Público",
        "category": "72212000 Programming services / E-Government",
        "amount": 3_400_000.0,
        "currency": "EUR",
        "url": "https://ted.europa.eu/en/notice/2026-S-130018",
        "summary": "Automated tender classification using CPV NLP models, OCDS open-data API publishing, and SME tender matching portal.",
        "content": (
            "Buyer: Ministerio para la Transformación Digital\n"
            "Country: ESP\n"
            "Estimated Value: EUR 3,400,000\n"
            "Scope: OCDS-compliant public procurement analytics, multilingual document extraction, and supplier alert APIs."
        ),
        "attachments": [],
    },
]


def build_curated_tenders(reference_date: date | None = None) -> list[Tender]:
    """Build curated China + Global tender records with dates anchored to reference_date."""
    today = reference_date or date.today()
    items: list[Tender] = []
    for spec in _CURATED_SPECS:
        pub_date = (today - timedelta(days=int(spec.get("days_ago", 0)))).isoformat()
        deadline_days = spec.get("deadline_days")
        deadline = (
            (today + timedelta(days=int(deadline_days))).isoformat()
            if deadline_days is not None
            else None
        )
        items.append(
            Tender(
                source=spec["source"],
                external_id=spec["external_id"],
                title=spec["title"],
                publish_date=pub_date,
                deadline=deadline,
                region=spec.get("region"),
                buyer=spec.get("buyer"),
                agency=spec.get("agency"),
                category=spec.get("category"),
                amount=spec.get("amount"),
                currency=spec.get("currency", "CNY"),
                url=spec.get("url"),
                summary=spec.get("summary"),
                content=spec.get("content"),
                attachments=list(spec.get("attachments") or []),
                raw={"curated": True, "origin": "fallback"},
            )
        )
    return items


def search_curated(
    keyword: str = "",
    days: int = 30,
    sources: Iterable[str] | None = None,
    region: str | None = None,
    since: str | None = None,
    until: str | None = None,
    min_amount: float | None = None,
    exclude: list[str] | None = None,
    limit: int = 50,
    reference_date: date | None = None,
) -> list[Tender]:
    """Filter curated fallback dataset with the same semantics as live/SQLite search."""
    today = reference_date or date.today()
    cutoff = (today - timedelta(days=max(days, 0))).isoformat() if days >= 0 else None
    source_set = {s.strip() for s in sources if s and s.strip()} if sources else None
    words = [w.strip().lower() for w in (keyword or "").split() if w.strip()]
    region_q = (region or "").strip().lower()

    matched: list[Tender] = []
    for tender in build_curated_tenders(reference_date=today):
        if source_set and tender.source not in source_set:
            continue
        if exclude and contains_any(tender.title, exclude):
            continue
        if cutoff and tender.publish_date and tender.publish_date < cutoff:
            continue
        if since and tender.publish_date and tender.publish_date < since:
            continue
        if until and tender.publish_date and tender.publish_date > until:
            continue
        if region_q:
            region_haystack = f"{tender.region or ''} {tender.buyer or ''} {tender.title}".lower()
            if region_q not in region_haystack:
                continue
        if min_amount and (tender.amount or 0) < float(min_amount):
            continue
        if words:
            haystack = " ".join(
                [
                    tender.title or "",
                    tender.buyer or "",
                    tender.region or "",
                    tender.category or "",
                    tender.summary or "",
                    tender.content or "",
                    tender.source or "",
                ]
            ).lower()
            if not any(word in haystack for word in words):
                continue
        matched.append(tender)

    matched.sort(key=lambda item: item.publish_date or "", reverse=True)
    return matched[:limit]


def get_curated_by_id(tender_id: str, reference_date: date | None = None) -> Tender | None:
    for tender in build_curated_tenders(reference_date=reference_date):
        if tender.id == tender_id:
            return tender
    return None
