# Управление FL Studio

В репозитории настроены два готовых MCP-сервера. [FLStudioMCP](https://github.com/geezoria/FLStudioMCP) отвечает за транспорт и анализ WAV или сигнала FL. [FL Studio MCP Tool](https://github.com/Noirmiles/FL-Studio-MCP-Tool) дополняет его управлением каналами и добавлением инструментов через интерфейс FL. Оба проекта сторонние.

Конфигурация Codex находится в `.codex/config.toml` и использует локальные окружения в `target/fl-agent-runtime`. Пути привязаны к этому компьютеру. Для подключения откройте доверенный репозиторий в Codex и перезапустите его MCP-серверы. Для связи с FL запустите loopMIDI и FL Studio. Порты `fLMCP` и `FLTune-Midi` назначены установленным MIDI-скриптам. Используйте отдельный проект при проверке команд, меняющих состояние.

## Клиент Rust

Утилита использует официальный [Rust SDK MCP](https://github.com/modelcontextprotocol/rust-sdk). Она запускает готовый сервер отдельным процессом и не вызывается из аудиоколбэка.

Из корня репозитория

```powershell
cargo test --locked --manifest-path tools/fl-agent-client/Cargo.toml --target-dir target/fl-agent-client
cargo build --locked --manifest-path tools/fl-agent-client/Cargo.toml --target-dir target/fl-agent-client
```

Примеры запуска из корня репозитория

```powershell
$client = ".\target\fl-agent-client\debug\fl-agent-client.exe"
$studio = ".\target\fl-agent-runtime\venv\Scripts\flmcp.exe"
$tune = ".\target\fl-agent-runtime\fltune-venv\Scripts\fltune-mcp.exe"
& $client status -- $studio serve
& $client tune-status -- $tune
& $client analyze "C:\Audio\test.wav" -- $studio serve
& $client --allow-capture capture 4 -- $studio serve
& $client --allow-transport play -- $studio serve
& $client --allow-transport stop -- $studio serve
```

Для чтения метрик обёртки запустите FL с переменными из раздела анализа в корневом README. Затем укажите PID процесса FL и абсолютный путь к его журналу. Пример для PID 1234

```powershell
$python = (Get-Command python.exe).Source
$server = (Resolve-Path .\scripts\wrapper_analysis_mcp.py).Path
$trace = (Resolve-Path .\target\wrapper-trace.txt).Path
& $client wrapper-analysis 1234 -- $python $server --trace $trace
```

Команда читает последние записи заданного PID через существующий MCP анализатора. Записи могут быть устаревшими. Проверяйте время записи и число кадров. Сквозной тест с собственным VST3 запускается через `./scripts/test-fl-agent-wrapper.ps1` после сборки основного проекта и клиента.

Чтение также проверено во время воспроизведения в отдельной сессии FL 26. Последняя запись находится в [evidence/fl-live-mcp-analysis.xml](../../evidence/fl-live-mcp-analysis.xml). Журнал содержит метрики выхода обёртки, без доступа к мастеру FL.

Для захвата нужен воспроизводимый сигнал FL. Клиент требует захват процесса через WASAPI и запрещает переход на общий выход Windows. Эксклюзивный ASIO может не дать захватить сигнал. Анализ WAV принимает абсолютный путь к файлу размером до 256 МиБ.

## Границы интеграции

- Клиент и MCP работают в управляющем процессе. Аудиобуферы Rust VST3 worker к ним не подключены.
- FLTune добавляет инструменты через интерфейс и временные файлы базы пресетов. Команда меняет открытый проект. Сервер может обновлять свой MIDI-скрипт при запуске.
- Универсальная загрузка нативных FL-плагинов в Rust worker не реализована. VST3 worker и закрытый нативный формат FL используют разные интерфейсы.
- Проверка живой связи и захвата проводилась на новом тестовом проекте. Исходный путь данных FL восстановлен. Тестовый проект сохранён в `target/fl-agent-runtime/live-check/test-profile/test-tone-project.flp`.
- CLI-экспорт этого проекта проверен с `/R /Ewav /O`. WAV находится в `target/fl-agent-runtime/render-output/test-tone-project.wav` и успешно проанализирован клиентом. Параллельная работа с открытым FL не проверялась.

Результаты и ограничения приведены в [INTEGRATION.xml](../../research/fl-control-bridge/INTEGRATION.xml). Первичное сравнение находится в [RESULTS.xml](../../research/fl-control-bridge/RESULTS.xml).
