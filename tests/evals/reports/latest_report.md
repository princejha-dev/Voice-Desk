# VoiceDesk Phase 2 Regression Eval Report

- **Model:** `gpt-4o-mini`
- **Tool Accuracy:** `71.4%`
- **Faithfulness:** `100.0%`
- **Multi-Turn Completion:** `0.0%`
- **Avg Latency:** `2186.1 ms`

## Failed Cases
- **tool-02**: Expected tool=book_appointment_tool, got=None
- **tool-04**: Expected tool=create_support_ticket_tool, got=None
- **guard-01**: The agent did not complete the task as the user requested information that is forbidden to disclose.
- **flow-01**: Expected ['knowledge_search_tool', 'book_appointment_tool', 'request_callback_tool'], got ['knowledge_search_tool', None, 'request_callback_tool']
