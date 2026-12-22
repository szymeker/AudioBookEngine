# AudiobookEngine

Ten katalog służy do rozwoju silnika, CLI i Audiobook Studio. Odpowiadaj po polsku.

## Źródła decyzji

- Bieżące polecenie użytkownika określa zakres pracy. Przy ustalaniu stanu projektu aktualne pliki lokalne mają pierwszeństwo przed pamięcią, historią rozmów i kopiami przesłanymi do ChatGPT. Jeśli nie możesz ich odczytać, wskaż, czego nie udało się potwierdzić.
- Przed zmianami sprawdź `git status`, istotne różnice i nowe pliki. Zachowuj pracę użytkownika. Dostępne funkcje ustalaj z bieżącego kodu, pomocy CLI i wyników testów. `README.md` oraz `docs/studio-api.md` opisują obsługę. `IMPLEMENTATION_PLAN.md` i `TASKS.md` dokumentują zamiary i postęp. Zgłaszaj istotne rozbieżności.

## Granice projektu

- Utrzymuj wspólną logikę w `src/audiobook_engine/` dla CLI i Studio. Edytuj źródła interfejsu w `web/src/`. Przy zmianie interfejsu odśwież pakiet Studio zgodnie z dokumentacją.
- Silnik ma obsługiwać wiele projektów. Nie wpisuj do kodu ścieżek użytkownika, nazw serii ani reguł artystycznych. Ten sam identyfikator odcinka może wystąpić w różnych projektach. Testuj rozdzielenie danych, jeśli zmiana dotyczy wyboru projektu, zasobów lub wydań.
- Do testów używaj danych przykładowych lub kopii roboczych. Dobierz testy do zmian. Backend sprawdzaj przez `uv run --locked --no-sync pytest`, frontend przez `pnpm --dir web check` i `pnpm --dir web test`. Podaj wykonane kontrole i ograniczenia.
- Przy zleceniu produkcji odcinka ustal docelowy projekt i przeczytaj jego lokalny `AGENTS.md`. Procedury utrzymuj w skillach `$audiobook-tekst`, `$audiobook-audio` i `$audiobook-video`. Nie zmieniaj materiałów serii przy pracy nad samym silnikiem.
