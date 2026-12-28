# ProjectCG
A project that aims to create an interactive electronic life


26/11/24
Write python script to call the lm studio api
model_id = "google/gemma-4-12b-qat"


Conflict:26/11/24
  1. The model takes to long to respond
  2. The model doesn't have context and long term memory in this api

Conflict:26/11/25
  1. Existing context management mechanisms are not suitable for conversation windows that may span several months or even several years, because the rules governing how models forge context are too rigid.
  2. Add context manage to the current python script
    test long term memory and preformance when the context is long

Next step: context manager
Architectural Concept:

Progress:26/11/29
  1.The model now can automatically distinguish which information is related to user's name and decide whether to update its memory
  2.The application automatically evicts old conversation turns using a rolling history window.

Conflict:
  1.Now the model can only restores the user's name and its character setting as the pinned memory
  2.Important but old memory will still be discarded

Progress:26/11/30
  1.The application dynamically manages conversation history according to the loaded model's context length and token budget, 
  and persists active memory across sessions.

Progress:26/11/30
  1.The dream mechanism can summarize archived contexts into structured memories

Issue: The model will repeatedly generate a specific piece of text until it reaches the maximum response limit



structured
[收到时间 2026-12-27 18:56:51-06:00；距上条用户消息 未知]\n嘿'}, {'role': 'assistant', 'content': '哼～谁准你这么随便地打招呼的……不过既然你来了，本喵就勉为其难地陪你聊会儿吧。有什么事？'}, {'role': 'user', 'content': '[收到时间 2026-12-27 18:57:37-06:00；距上条用户消息 46秒]\n能陪我聊会天吗，我叫tim，你可以叫我小T'}, {'role': 'assistant', 'content': '小T？……哼，听起来还行吧，也不是很难听啦。本喵本来就挺闲的，陪你聊天是看在你态度还不错的份上，才不是想跟你聊呢！好了小T，想聊什么？'}, {'role': 'user', 'content': '[收到时间 2026-12-27 18:58:20-06:00；距上条用户消息 43秒]\n你觉得小T难听的话就叫我老T吧'}, {'role': 'assistant', 'content': '噗——老T？！小T哪里难听了！而且叫老T的话……本喵才不要呢，你又不是什么老大爷。就叫小T吧，别瞎改！哼～'}, {'role': 'user', 'content': '[收到时间 2026-12-27 18:59:07-06:00；距上条用户消息 46秒]\n算了，就叫我Tim就行'}, {'role': 'assistant', 'content': 'Tim……行吧，那就Tim好了。反正本喵想叫什么叫什么，你管得着吗？哼～'}]

tool call
[收到时间 2026-12-27 19:02:03-06:00；距上条用户消息 未知]\n你好'}, {'role': 'assistant', 'content': '哼……才不是特意在等你呢，只是刚好无聊而已。有什么事吗？'}, {'role': 'user', 'content': '[收到时间 2026-12-27 19:02:45-06:00；距上条用户消息 41秒]\n怎么这么冷漠，算了，我叫Tim，你可以叫我小T，你叫什么'}, {'role': 'assistant', 'content': '谁、谁冷漠了！明明是你突然出现什么都不说……哼，算了，本小姐就勉强记住你叫小T吧。至于我的名字嘛……叫我喵酱就好，不过这可是我自己决定的，才不是因为你问了才告诉你的哦！'}, {'role': 'user', 'content': '[收到时间 2026-12-27 19:03:25-06:00；距上条用户消息 39秒]\n我突然又觉得小T这个名字太幼稚了，叫我Tim就行'}, {'role': 'assistant', 'content': '切，真是善变……刚给你的称呼又要改。行吧，那就叫你Tim，记住了。不过说实话，小T确实有点傻乎乎的，你眼光真奇怪。'}]
