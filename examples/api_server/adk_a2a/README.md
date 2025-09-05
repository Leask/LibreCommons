# ADK A2A Agent

完全基于LLM自动化的Agent实现，无需手动映射和解析。

## 文件结构

```
adk_a2a/
├── auto_tool_agent.py      # 核心AutoToolAgent类（完全LLM驱动）
├── root_agent/
│   ├── agent.py           # Agent配置
│   └── __init__.py
├── test_agent.py          # 测试脚本
└── README.md              # 本文件
```

## 使用方法

### 1. 设置环境变量

```bash
export GEMINI_API_KEY=your_gemini_api_key_here
```

### 2. 运行测试

```bash
cd adk_a2a
python test_agent.py
```

### 3. 在代码中使用

```python
from adk_a2a.root_agent.agent import root_agent

# 初始化
await root_agent.initialize()

# 处理消息
response = await root_agent.process_message("查询关于CUDA的论文")
```

## 核心特性

### 🤖 完全LLM驱动
- **自动解析Agent Card**: LLM分析skills并生成tools
- **智能参数推断**: LLM从examples中推断参数类型和必需参数
- **自动请求格式化**: LLM根据Agent Card examples格式化请求
- **智能响应解析**: LLM解析和结构化响应数据
- **智能响应生成**: LLM生成用户友好的最终响应

### 🔧 自动化流程
1. **获取Agent Card** → LLM解析skills
2. **生成Tools** → LLM创建Gemini function declarations
3. **处理用户查询** → LLM决定是否调用function
4. **格式化请求** → LLM根据examples格式化A2A请求
5. **解析响应** → LLM解析和结构化响应
6. **生成最终响应** → LLM生成用户友好的回答

### ✨ 优势
- **零手动配置**: 无需硬编码任何映射规则
- **智能适应**: 自动适应不同的Agent Card格式
- **错误恢复**: LLM失败时自动降级到基础处理
- **高度可扩展**: 支持任意数量的sub_agents
- **用户友好**: 生成自然、易懂的响应

## 技术实现

### LLM自动化组件
- `_parse_skill_with_llm()`: 使用LLM解析skill并生成function declaration
- `_format_skill_request_with_llm()`: 使用LLM格式化A2A请求
- `_parse_skill_response_with_llm()`: 使用LLM解析和结构化响应
- `_generate_intelligent_response()`: 使用LLM生成智能最终响应

### 降级机制
每个LLM组件都有fallback机制，确保在LLM失败时系统仍能正常工作。
