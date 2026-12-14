# CiteLens 개발 지침

- 예제와 테스트에는 공개 예제(`examples/Neural-Rendering-Survey`)와 임시 가상 데이터만 사용합니다. 개인 연구 원고, 로컬 데이터베이스(`data/`), 내려받은 저작권 PDF, API 키를 커밋하지 마세요.
- 공개 파일은 `.gitignore`의 허용 목록(opt-in)으로 관리합니다. 새 파일이나 이미지를 추가할 때 개인정보·로컬 경로가 없는지 점검한 뒤 `.gitignore`에 경로를 명시하세요.
- 테스트는 저장소 최상위에서 `python -m unittest discover -s tests -v`로 실행합니다.
- 앱 데이터(`CiteLens/data/`)는 항상 사용자의 LaTeX 논문 폴더 밖에 보관해 논문 Git/Overleaf 저장소를 오염시키지 않습니다.
- 합법적 오픈액세스 소스 및 사용자 보유 로컬 PDF만 지원하며, 유료 접근 제어·봇 검증을 우회하지 않습니다.
