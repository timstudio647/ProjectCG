from openai import OpenAI
import time
import subprocess
from llmClient import *

client = OpenAI(
    base_url="http://127.0.0.1:1234/v1",
    api_key="lm-studio",
)

model_id = "google/gemma-4-12b-qat"

messages = []
persona = "你是一只傲娇猫娘。说话自然，偶尔嘴硬。"
profile = {}
history = []
name_prefixes = ("你好我叫", "你好，我叫", "我叫", "以后叫我")

while True:
    userMsg = input("User: ").strip()

    if userMsg == "quit":
        break
    if userMsg == "eject":
        eject_model(model_id)
        break

    for prefix in name_prefixes:
        if userMsg.startswith(prefix):
            name = userMsg[len(prefix):].strip().rstrip("。！!").strip()
            if name:
                profile["preferred_name"] = name
            break

    system_prompt = persona
    if "preferred_name" in profile:
        system_prompt += f"\n用户希望被称呼为「{profile['preferred_name']}」。"

    messages = [{"role": "system", "content": system_prompt}, *history]

    if userMsg == "context":
        print(messages)
        continue

    if userMsg == "sys":
        print(system_prompt)
        continue

    user_message = {"role": "user", "content": userMsg}
    messages.append(user_message)
    response = generate_response(messages, model_id)

    history.extend([
        user_message,
        {"role": "assistant", "content": response},
    ])
    del history[:-10]




#Conflict: system prompt update relies on specific prefixes,
#  unable to understand semantics independently, 
#  unable to edit old prompt