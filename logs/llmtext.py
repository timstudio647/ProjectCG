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

while True:
    userMsg = input("User: ")

    if userMsg == "quit":
        break

    if userMsg == "eject":
        eject_model(model_id)
        break

    if userMsg == "context":
        print("\n",messages,"\n---------------------------------------------")
        continue


    messages.append({
        "role": "user",
        "content": userMsg
    })

    response = generate_response(messages, model_id)
    

    messages.append({
        "role": "assistant",
        "content": response
    })




#test input: 
# hi, introduce yourself!
# hi, ask me a silly question
# hi, I have a story here: Three logicians walk into a bar. The bartender looks up and asks, "Do you all want a beer?" The first logician thinks for a moment and says, "I don't know." The second logician also thinks for a moment and says, "I don't know." The third logician smiles confidently and says, "Yes!"