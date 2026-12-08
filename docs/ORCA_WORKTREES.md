# Orca 워크트리 표시

`config.json`에 다음을 설정하고 대시보드를 재시작합니다.

```json
"worktrees": {
  "source": "orca",
  "orca_cli": "/Applications/Orca.app/Contents/Resources/bin/orca"
}
```

설치 위치가 다르면 `orca_cli`를 수정하세요. 실행 중인 Orca의 공식 CLI를 통해 60초마다 목록을 읽습니다. 로컬에 있는 별도 Git 워크트리만 표시하고 원래 저장소와 일반 폴더, 원격 워크트리는 제외합니다. 별도 워크트리가 없으면 “워크트리 없음”, 조회가 실패하면 “연결 안 됨”이 표시됩니다.

변경 파일 수와 연결된 훅 세션의 작업 상태를 표시합니다. 타일을 누르면 해당 워크트리를 Orca에서 엽니다. 이 모드의 삭제와 정리는 Orca에서 진행합니다. Herdr 모드는 기존 설정과 동작을 유지합니다.

개발 세션의 샌드박스에서 `runtime_access_denied`가 발생하면 일반 터미널에서 `orca worktree list --limit 10000 --json`으로 연결을 확인할 수 있습니다. 이 오류는 워크트리가 없다는 뜻이 아닙니다.
