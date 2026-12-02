# 이전 실험 코드를 두는 자리

계정주 PC의 `C:\big21\projectNewLab`(에이전트화 전의 실험 코드)을 이 아래에 복사해 둔다. 비어 있으면 없는 것이고, 없다고 멈추지 않는다.

복사하는 명령(Windows, 새 폴더의 맨 위에서). 키와 큰 폴더는 빼고 가져온다:

```
robocopy C:\big21\projectNewLab reference\prototype /E /XD .git node_modules .venv venv __pycache__ .pytest_cache /XF .env .env.* *.pem *.key
```

- 읽기만 한다. 고치지 않고, 여기 있는 코드를 import 하거나 실행 경로에 넣지 않는다.
- 무엇을 참고하고 무엇을 따르지 않는지는 `reference/README.md`의 "이전 실험 코드" 절에 있다.
- 실제 개인정보가 든 파일은 넣지 않는다.
