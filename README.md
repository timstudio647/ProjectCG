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






