# from transformers import AutoModelForCausalLM, AutoTokenizer

# model_name = "Qwen/QwQ-32B"

# model = AutoModelForCausalLM.from_pretrained(
#     model_name,
#     torch_dtype="auto",
#     device_map="auto"
# )
# tokenizer = AutoTokenizer.from_pretrained(model_name)

# prompt = "How many r's are in the word \"strawberry\""
# messages = [
#     {"role": "user", "content": prompt}
# ]
# text = tokenizer.apply_chat_template(
#     messages,
#     tokenize=False,
#     add_generation_prompt=True
# )

# model_inputs = tokenizer([text], return_tensors="pt").to(model.device)

# generated_ids = model.generate(
#     **model_inputs,
#     max_new_tokens=32768
# )
# generated_ids = [
#     output_ids[len(input_ids):] for input_ids, output_ids in zip(model_inputs.input_ids, generated_ids)
# ]

# response = tokenizer.batch_decode(generated_ids, skip_special_tokens=True)[0]
# print(response)

import requests
import json

# 定义请求的 URL
url = "http://localhost:11434/api/generate"

# 定义请求的头部信息
headers = {
    "Content-Type": "application/json"
}

# 定义请求的负载数据
data = {
    "model": "llama2",  # 使用的模型名称
    "prompt": "为什么天空是蓝色的？",  # 提示词
    "stream": False  # 是否启用流式响应
}

# 发送 POST 请求
response = requests.post(url, headers=headers, data=json.dumps(data))

# 检查响应状态码
if response.status_code == 200:
    # 解析响应的 JSON 数据
    result = response.json()
    # 输出模型的生成结果
    print("模型响应:", result.get("response", "无响应内容"))
else:
    print("请求失败，状态码:", response.status_code)
