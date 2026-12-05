What will the testing suite check?
No.	Testing area	What we verify
1	Project health	Imports, configuration, application startup
2	Intent detection	Audit, research, improve, status, stop, approval
3	Conversation context	Remembers previous messages and products
4	Product resolution	Exact title, ID, missing and duplicate products
5	Catalog audit	Finds incomplete product information
6	Product research	Evidence, sources and unsupported claims
7	Suggestions	Relevant and product-specific recommendations
8	AI failover	Gemini, Groq, Ollama and optional xAI
9	Task management	Creates, tracks and completes tasks correctly
10	Approval workflow	Approval, rejection and cancellation
11	Shopify updates	Only approved fields are changed
12	API endpoints	Chat, confirmation, audit and health APIs
13	Error handling	API failures, timeouts and invalid requests
14	Security and safety	No unauthorized writes or credential exposure
15	Conversation flow	Multi-turn agent behaviour and no repeated actions
16	Frontend integration	Chat requests, responses, loading and error states


current status:


Test	Testing area	Latest result
01	Project health	12 passed
02	Intent detection	29 passed
03	Conversation context	23 passed
04	Product resolution	31 passed
05	Catalog audit	5 passed
06	Product research	Timeout
07	AI failover	3 scenarios passed

AI provider	Available model combinations
Gemini	26
Groq	6
Ollama	1
Grok (xAI)	1
Total	34