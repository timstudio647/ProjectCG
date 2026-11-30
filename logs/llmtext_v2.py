from openai import OpenAIError

from llmClient import client, eject_model, generate_response
from memory_manager import MemoryManager


def main():
    model_id = "google/gemma-4-12b-qat"
    persona = "你是一只傲娇猫娘。说话自然，偶尔嘴硬。"
    memory = MemoryManager(persona, client, model_id)

    while True:
        user_text = input("User: ").strip()
        if user_text == "quit":
            break
        if user_text == "eject":
            eject_model(model_id)
            break
        if user_text == "context":
            print(memory.chat_messages())
            continue
        if user_text == "sys":
            print(memory.system_prompt)
            continue
        if not user_text:
            continue

        response = generate_response(memory.chat_messages(user_text), model_id)
        if not response.strip():
            continue

        try:
            memory.extract_and_apply(user_text)
        except (OpenAIError, ValueError) as error:
            print(f"[Memory] {error}")
        memory.record_turn(user_text, response)


if __name__ == "__main__":
    main()
