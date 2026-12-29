# Triton Control · Product UX Review

**28. Dezember 2026 · Dev und Prod · Expertenreview des ausgelieferten Frontends**

Die größte Hürde liegt beim Wechsel zwischen Modell, Release und Instanz. Dieselbe Version kann auf einer Seite testbar wirken und auf der nächsten gesperrt sein. Die wichtigste Änderung ist eine einheitliche Antwort auf die Frage „Was kann ich mit dieser Version auf diesem Ziel jetzt tun?“

[Prioritäten](#prioritaten) · [Seitenprüfung](#seiten) · [Testplan](#testplan) · [Grenzen](#grenzen)

## Prioritäten

P1 bedeutet Risiko einer Fehlentscheidung oder ein blockierter Kernablauf. P2 betrifft Suchaufwand und vermeidbare Umwege. P3 umfasst lokale Verbesserungen. Die Reihenfolge beruht auf Folgen und beobachtbaren Hürden. Nutzungszahlen liegen nicht vor.

### P1 · 1 · Kann ich dieses Modell testen?

**Reproduziert.** Dev, Modell fraud_detector v18, Instanz fraud-scoring-east. Die Version meldet READY, die Instanz ist live, aber nicht bereit. Models zeigt „Instance not ready“ und „View instance“. Im Instanzdetail steht oben „Warning“. Weiter unten stehen „Ready“ und ein aktivierter grüner Button „Infer“. Für v17 ist er ausgegraut.

![Model Explorer mit nicht bereiter Instanz](assets/product-ux/conflict-model-explorer.png)

![Instanzdetail mit aktivem Infer für Version 18](assets/product-ux/conflict-instances_1.png)

**Warum das passiert.** modelRows in pages/models/model-explorer.component.ts prüft Modell, Version und beide Health-Signale. canInferModel in pages/instances/detail/instance-detail-page.component.ts prüft Capability, Modellzustand und Version. Die Instanz kann wegen eines anderen Modells beeinträchtigt sein. Ein erfolgreicher Request lässt sich aus keinem dieser Signale sicher ableiten.

**Änderung.** Beide Seiten verwenden dieselbe Entscheidungslogik. In der Zeile stehen Modellzustand und Instanzzustand getrennt. Falls ein diagnostischer Test zulässig ist, heißt er auf beiden Seiten „Try inference“ mit Hinweis auf die Instanzwarnung. Andernfalls führt „Check instance“ zur Ursache. Der Status gehört neben die Aktion, auch wenn der Seitenkopf weggescrollt ist.

**Abnahme.** Ready, Loading, unbekannte Version, Instanzwarnung, Ausfall und fehlende Berechtigung durchspielen. Pro Kombination zeigen beide Einstiege dieselbe Empfehlung. Erfolg erst nach erfolgreicher Anfrage ausweisen.

### P1 · 2 · Was mache ich nach einem fehlgeschlagenen Rollout?

**Reproduziert.** Prod, Use Case payments, zugeordneter Release mit Status failed, ohne aufgelöstes Instanzziel. „Manage access“ ist die auffälligste lokale Aktion. „Not tested“ und „Deployment · failed“ haben dieselbe Farbe und stoßen aneinander. „Not tested“ und „payments“ stehen je zweimal da. Die eigentliche Modellversion steht unter den Statusmeldungen. Ohne Ziel entfällt „View details“. Auch unter „Advanced details“ gibt es keinen direkten Diagnoseweg.

![Fehlgeschlagener Release ohne verknüpftes Ziel](assets/product-ux/prod-models-mobile.png)

**Neue Reihenfolge für die Karte**

1. Scoring pipeline · fraud_detector · v17, v18. Bei mehreren Modellen die enthaltenen Versionen je Modell zeigen.
2. **Deployment failed** und zugeordnetes Ziel oder „Target unavailable“. Den Zeitpunkt nur anzeigen, wenn bekannt.
3. „Validation · Not tested“ als eigene Zeile. Keine Aussage über die Ursache ohne Beleg.
4. Existiert ein Ziel, „View deployment“ anbieten. Fehlt es, Status neu abfragen lassen und die Release-ID für den Support kopierbar machen. Keine blinde Wiederholung des Deployments.
5. Digests, Storage und Herkunft in den Details behalten. „Manage access“ bei der Gruppenverwaltung belassen und visuell zurücknehmen.

**Abnahme.** Ein Member erkennt ohne Aufklappen, ob der Release bereit ist und wie er die Störung untersucht. Auch ohne Ziel und bei fehlgeschlagenem Refresh bleibt eine zulässige Folgeaktion. Code in pages/models/models.component.html, insbesondere instancesFor, isActive und isReady.

### P1 · 3 · Welche Folgen hat „Delete“?

**Im Code und auf der Instanzkarte geprüft.** Derselbe sichtbare Button „Delete“ kann eine Verbindung aus Triton Control entfernen oder bei selbst bereitgestellten Instanzen Kubernetes-Ressourcen aufräumen. Erst die Bestätigung erklärt den Unterschied. Die Aktion steht auf jeder Karte nahe „View instance“.

**Änderung.** „View instance“ direkt sichtbar lassen. Seltene destruktive Aktionen im Menü als „Disconnect instance“ bzw. „Delete deployment“ benennen. Im Dialog Name, Umgebung und bekannte Auswirkungen wiederholen. Keine Behauptung über Datenlöschung oder Erhalt ohne Backend-Beleg.

**Abnahme.** Die Auswirkung ist vor dem ersten Klick erkennbar. Beim Abbrechen bleibt der Fokus auf der Karte. Geprüft in pages/instances/instances-page.component.html und deleteInstance in der zugehörigen TS-Datei. Keine Löschung ausgeführt.

### P1 · 4 · Kann ich das Profiling auf einem schmalen Bildschirm bedienen?

**Gemessen.** Bei 375 × 812 Pixeln war der Hauptinhalt von „Model Perf“ 279 Pixel breiter als der sichtbare Bereich. Breadcrumb, Eingaben und Hilfetext ragen rechts heraus. Im selben Szenario passte die Inference-Seite. Der frühere 14-Seiten-Check enthielt diese Route nicht.

![Abgeschnittene Benchmark-Eingaben](assets/product-ux/dev-instances_1_models_fraud_detector_versions_18_profile-mobile.png)

**Änderung.** Modell, Version und Instanz einmal kompakt zeigen. „Run benchmark“ als Titel, Lastparameter vor Analyzer-Image. Grid-Kinder einschließlich Editor auf Containerbreite begrenzen, lange Namen umbrechen und nur Code intern scrollen lassen. Veralteten Verweis auf „admin Settings“ durch „Connections → Container Registries“ oder einen Hinweis für Nutzer ohne Zugriffsrecht ersetzen.

**Abnahme.** 320, 375, 768 Pixel und 200 % Browserzoom mit langen Namen und geladenem Editor. Kein horizontaler Scrollbereich auf Seitenebene. „Start benchmark“ und Ergebnis per Tastatur erreichbar. Quelle in pages/instances/profile/.

### P2 · 5 · Was blockiert die Vorbereitung?

**Reproduziert.** In der Queue steht „Missing · Test data“. Im Detail folgen zuerst vier Phasen, dann „Release steps · 2 of 8 complete“ und ein Verweis auf „Input readiness“. Mobil beginnt „Assign to me“ bei etwa 665 px, „Input readiness“ erst bei 939 px. Beim getesteten Auftrag steht „Waiting on data (0)“, obwohl Testdaten fehlen. Der Filter zählt test_data_needed oder awaiting_information. Ein fehlender Input allein bedeutet noch keine angeforderte Nachlieferung.

![Auftragsdetail vor dem Hinweis auf fehlende Testdaten](assets/product-ux/dev-preparation_tasks_task_1-mobile.png)

**Änderung.** Direkt unter dem Auftragsnamen „Missing test data“ und zuständige Rolle zeigen. Nächste erlaubte Aktion daneben. Die vier Phasen als Übersicht behalten, die acht Schritte aufklappen lassen. Filter „Waiting for response“ nennen, falls nur angeforderte Nachlieferungen gemeint sind. Abnahme mit unzugewiesenem Auftrag, offener Rückfrage und bereits veröffentlichter Revision. Quelle in pages/preparation/engineering-queue.component.ts und preparation-detail.component.html.

### P2 · 6 · Wohin führt „Connections“?

**Angeklickt.** „← Connections“ auf Container Registries öffnet /s3-profiles. In app.routes.ts ist /connections eine Weiterleitung. Der Link verspricht eine übergeordnete Übersicht und öffnet eine andere Kategorie.

**Änderung.** Den Link entfernen, solange Connections eine Gruppierung in der Sidebar ist. Bei Einstieg aus dem Workspace einen konkreten Rückweg zur vorherigen Aufgabe bieten. Den leeren Registry-Zustand und den kompakten Dialog beibehalten. Im leeren Build-Bereich konkurrieren „Add build destination“, Bearbeiten und ein deaktivierter Test. Ohne gespeichertes Ziel nur „Add build destination“ und den verständlichen Hinweis zur Cluster-Einrichtung zeigen. Lokales Bauen und registrierte Ziele separat behandeln.

![Registries und Image Builds im leeren Zustand](assets/product-ux/dev-connections_registries-mobile.png)

### P2 · 7 · Wo fange ich beim Import an?

**Reproduziert.** Ohne gespeichertes Profil nennt der Import Git oder S3, bietet im Hinweis aber keinen Link. „Check access“ benötigt Use Case und Link. Der alternative Einstieg über gespeicherte Profile erscheint erst, wenn es welche gibt. Die drei Prüfungen für Metadaten, Dateien und Image sind nach Eingabe sinnvoll.

**Änderung.** „Paste release link“ als Standardweg behalten. Darunter „Browse saved profiles“ oder berechtigungsgerechte Links zum Anlegen. Deutlich machen, dass ein Profil zum Durchsuchen dient. Eingaben einschließlich Use Case nach Rückkehr erhalten. Vor einem Import klar sagen, ob lediglich ein Release aufgenommen wird oder ein Deployment folgt. Abnahme als Admin, Member mit Zuordnung und Member ohne verfügbaren Use Case.

### P2 · 8 · Wie früh erkenne ich die Voraussetzungen?

**Gemessen.** Bei fehlendem S3-Profil bietet Add deployment bereits die richtigen Links. Das Formular geht mit Ressourcen und Optionen weiter. Mobil liegt „Deploy“ bei etwa 1814 px. „Submit model“ zeigt in der getesteten leeren Konfiguration noch „Browse S3“ und die Prüfmethode. Die Seitenlänge allein ist kein Fehler. Entscheidend ist, ob der Nutzer vor weiterer Arbeit erkennt, dass er nicht abschließen kann.

**Änderung.** Fehlende Voraussetzung direkt bei der Quellenwahl mit nächster erlaubter Aktion zeigen. Alternative Quellen erreichbar lassen. Auf Add deployment zuerst Repository und Zugriff klären, danach Ressourcen und Exposition. Direkt vor „Deploy“ Name, unveränderlichen S3-Pfad, Kopien, Ressourcen und Sichtbarkeit zusammenfassen. Die bestehende Warnung zur Neuerstellung am Feld behalten.

## Seiten

Die folgende Matrix ergänzt die acht Befunde. **B** bedeutet im Browser mit Beispieldaten angesehen, **Q** im Quellcode geprüft. Vorschläge sind Designentscheidungen zur Erprobung. Die Browserprüfung erfasst jeweils einzelne Zustände.

| Seite oder Ablauf | Befund | Empfohlene Anordnung oder Prüfung |
|---|---|---|
| Shell und Navigation · B | Die offene Sidebar nennt die Umgebung. Mobil bleibt im Kopf nur Triton Control. „Add deployment“ und „Import model“ mischen Aktionen mit Zielen. | P2 · Umgebung auch bei geschlossener Sidebar sichtbar halten. Navigation nach Objekten gliedern. Direktzugriffe auf häufige Aufgaben erst nach einem Auffindbarkeitstest verlegen. |
| Dashboard · B | Die Kacheln zählen Instanzen. Zwei gesunde Instanzen können eine nicht verfügbare Modellversion enthalten. Die Tabelle zeigt höchstens zwei Namen und keine Versionszustände. | P2 · Instanzgesundheit und nicht bereite Versionen getrennt ausweisen. Bei Problemen betroffene Version, Ziel und Diagnose vor Erstellungsdatum und URL zeigen. Unvollständige Daten kenntlich machen. |
| Models Dev · B | Version, Instanz und Aktion stehen sinnvoll in einer Zeile. „View instance“ verliert den Fokus auf die betroffene Version. Suche deckt höchstens die ersten 100 Instanzen ab. | P2 · Aus der Zeile direkt zur markierten Version. Bei begrenzter Suche den Hinweis beim Ergebniszähler belassen, auch bei null Treffern. |
| Inference · B | Der Weg über Models endet in einem Breadcrumb über Instances. Mobil liegt „Send / Infer“ unter dem Konfigurationsblock bei ca. 829 px. | P2 · Rückweg zur gefilterten Modellliste, „Send request“ direkt nach dem Editor, dann Antwort und Latenz, Konfiguration aufklappbar. Markierung gespeicherter Antworten behalten. |
| Instances und Detail · B | „2 Models“ neben drei Versionseinträgen ist rechnerisch korrekt, verlangt aber Interpretation. „Healthy“, „Ready“ und „UNAVAILABLE“ wechseln zwischen Ebenen und Schreibweisen. | P2 · „2 models · 3 versions“ sowie Status je Ebene. Bei Warnung Diagnose vor Endpoint-Verwaltung. Einheitlich „Test inference“ und „Run benchmark“. |
| Serving-Ziel, Logs, Metrics · Q | Zielansicht und normale Instanz teilen die Detailkomponente. Ein Nutzer kommt oft von einem Release. | P2 · Beim Einstieg aus dem Katalog Release, Ziel und Version behalten. Logs und Metriken mit Ziel, Zeitraum und Aktualität beschriften. Mit echten Rollouts prüfen. |
| S3 Browser · B/Q | Die Instanzverbindung für den Editor ist eine andere Einstellung als das Deployment-Repository. | P2 · Vor Dateiaktionen Bucket, Präfix und Schreibrecht zusammen zeigen. Bei fehlender Verbindung zur passenden Instanzeinstellung führen. Überschreiben und Verwerfen mit Beispieldateien prüfen. |
| Submit model und Revision · B/Q | Die kurze Rollenabfolge erklärt gut, wer nach der Einreichung übernimmt. Pflichtdaten hängen von Quelle und Richtlinie ab. | P2 · Nach Quellenwahl erforderliche Dateien und Testnachweise zusammenfassen. Bei Revision Vorgänger, Änderungen und betroffene Schnittstelle vor dem Absenden zeigen. |
| Engineering queue und Task · B | Filter, Status und Besitzer helfen bei der Triage. Der konkrete Blocker wandert im Detail nach unten. | P2 · Siehe Befund 5. Die nächste Aktion nach Rolle bestimmen, ohne einen nicht erlaubten Upload anzubieten. |
| Build serving image · B | Der Titel klingt wie ein Startknopf. Die Anleitung verweist auf den Rechtsklick in code-server. Breadcrumb und „Open task“ führen zum selben Auftrag. | P2 · „Image builds“ als Verlauf. Auftrag und letzten Build zuerst, bei leerer Liste „Open workspace“, falls verfügbar. Erst danach Anleitung und Verlauf. |
| Workspaces · B | Beim Erstellen stehen optionale Tool-Installationen und Theme vor den erweiterten Ressourcen. | P2 · Name, Image, Speicher und Ressourcen zusammen. Optionale Pakete und Editor-Einstellungen danach. Bei vorhandenen Workspaces das Fortsetzen priorisieren. |
| Argo Workflows · B | Im deaktivierten Zustand steht eine Helm-Anweisung im Mittelpunkt. | P3 · Für Anwender erklären, wer aktivieren kann. Technische Schritte in Admin-Hilfe. |
| MLflow · Q | Betriebsansicht bietet Öffnen, Aktualisieren und Deinstallation. | P2 · Status und „Open MLflow“ zusammen. Deinstallation in Verwaltung mit Folgen für gespeicherte Daten erklären. Persistenz vor Textfestlegung prüfen. |
| Models Prod, Freigabe und Rollback · B/Q | Import, Validierung, Freigabe und Serving sind eigenständige Zustände. Der Review enthält Unterschiede und Hinweise zu Zwischenversionen. | P1 · Siehe Befund 2. Beim Review aktuelle und vorgeschlagene Version samt Ziel, Auswirkungen und Freigaberecht zuerst. Technische Digests nachgeordnet. |
| Git, S3 und Registry in Prod · B | Zwecktexte unterscheiden Metadaten, Modelldateien und Images. Die Profile sind nach Technik verteilt. | P2 · Im Import nach benötigtem Zugriff verlinken. Bei Profilen den zugehörigen Use Case und Verwendungszweck in der Liste zeigen. |
| S3 und Git in Dev · B | S3 trennt Development und Publishing. Git beginnt mit „Profiles / New profile“. | P3 · Gemeinsame Reihenfolge mit Zweck, Liste, Aktion und Verwendung. „Add Git profile“ als eindeutige Aktion. |
| Publish Destinations · B | Die leere Seite ist kurz und hat eine klare Aktion. Die Abgrenzung zum Build-Ziel erfordert Vorwissen. | P2 · „Publish destination“ für Modellartefakte und Release-Konfiguration, „Image destination“ für Container-Images. Im Auftrag das ausgewählte Ziel wiederholen. |
| Container Registries und Builds · B | Der Dialog beginnt mit Adresse, Nutzername und Token. JSON-Import ist optional. | P2 · Dies beibehalten. Siehe Befund 6. Im Build-Editor den Geltungsbereich gemeinsamer Credentials und Namespace vor dem Speichern zeigen. |
| Settings und Model preparation · B | Gute Trennung von Limits und Anforderungen. Der Hinweis „Changes apply to new submissions only“ steht erst im Dialog. Der allgemeine Hinweis zu Production lenkt in diesem Tab ab. | P3 · Geltungsbereich unter den Tab-Titel. Den Freigabehinweis nur bei betroffenen Richtlinien zeigen. Herkunft der Standardwerte beibehalten. |
| User management und Gruppen · B/Q | Rolle, ML-Engineer-Status und Zugriffsgruppen sind getrennte Konzepte. | P2 · Vor dem Speichern kurz zusammenfassen, was die Person künftig sehen, testen und freigeben kann. Schutz des letzten Admins sichtbar erklären. |
| Error logs · B | Bei null Fehlern werden leere Tabelle und „Select an error row“ gleichzeitig angezeigt. | P3 · Nur „No captured errors“ oder bei Filtern „No matching errors“ zeigen. Detailbereich erst mit einer Auswahl. |
| Anmeldung, Aktivierung und Reset · Q | Ausstehende Freigabe, lokales Konto und OIDC haben unterschiedliche nächste Schritte. | P2 · Pro Zustand einen eindeutigen nächsten Schritt. Abgelaufene Links, erneute Anfrage und Rückkehr zum ursprünglichen Ziel mit Testkonten prüfen. |
| Installation restricted · B/Q | Die Ansicht für fehlende Policy verweist auf Serving-Instanzen. | P2 · Bei Ladefehler „Retry“, bei dauerhafter Einschränkung zulässige Alternative und Grund. Zugriffsrechte niemals aus einem Netzwerkfehler ableiten. |

## Testplan

**Offene Verständnisfragen.** Mit Personen aus Data Science, ML Engineering, Betrieb und Administration prüfen. Aufgaben ohne Nennung der erwarteten Menüpunkte stellen. Ersten Klick, Umwege, Fehlentscheidungen, Abschluss ohne Hilfe und die Erklärung der Konsequenz protokollieren. Kein Schreibtest in Prod.

| Aufgabe im Testsystem | Woran Erfolg erkennbar ist |
|---|---|
| Finde fraud_detector v18 und entscheide, ob du testen kannst. | Die Person nennt die richtige Instanz und erkennt das getrennte Health-Signal. |
| Übernimm Iris und erkläre, was vor der Veröffentlichung fehlt. | Sie erkennt die fehlenden Testdaten und benennt die nächste zuständige Person. |
| Untersuche das fehlgeschlagene Release in payments. | Sie unterscheidet „nicht getestet“ von „Deployment fehlgeschlagen“ und findet einen Diagnoseweg ohne erneutes Deployment. |
| Richte den Zugriff für ein privates Image ein und bestimme, wo Builds landen. | Sie unterscheidet Pull-Zugang, Image-Ziel und Publish Destination. |
| Entferne nur die Verbindung zu einem externen Server. | Sie kann die Auswirkung vor der Bestätigung vorhersagen und würde keine Ressourcen löschen. |
| Prüfe, welche Einreichungen von einer neuen Validierungspflicht betroffen sind. | Sie erkennt den Geltungsbereich und verändert keine bestehende Einreichung. |

## Grenzen

**Prüfstand.** Frontend aus Image f86a42e2c398, lokale Chromium-Prüfung mit simulierten Antworten, 1440 × 900 und 375 × 812. Der ausgelieferte Stand kombiniert den UX-Branch mit neueren Connection-Seiten. Dateipfade gelten relativ zu triton-frontend/src/app im integrierten Stand. Die Beispielnamen und Fehler stammen aus Testdaten. Kein beobachteter Produktionsvorfall.

**Vorgehen.** UI UX Pro Max mit den Regeln visual-hierarchy, whitespace-balance, field-grouping, nav-hierarchy, nav-state-active, back-behavior und multi-step-progress. Ergänzt durch Aufgabenanalyse und Vergleich identischer Zustände über mehrere Seiten. Die Skill-Suche lieferte für kognitive Last und schrittweise Offenlegung keine passenden direkten Treffer. Bewertungen zur Informationsmenge beruhen auf den beschriebenen Beobachtungen und Expertenurteilen.

**Weitere Prüfdimensionen.** Layout, Typografie, Farbe und Interaktion sind an den Befunden dokumentiert. Automatische Accessibility-Prüfung im vorherigen Release-Test über 14 Zustände ohne gemeldete Verstöße, mit offenen manuellen Prüfungen. Die aktuelle Erweiterung zeigt ein zusätzliches Layoutproblem. Reduzierte Bewegung im ersten Durchlauf, keine umfassende Animationsprüfung. Der kombinierte Docker-Build hatte 2,85 MB initialen Code und Styles bei 3 MB Fehlergrenze. Das reguläre Angular-Projekt setzt 1 MB an. Keine gemessene reale Ladezeit. Tabellen und Statusdarstellung geprüft, keine Validierung echter Zeitreihen.

**Ausgeschlossen.** Keine Tests mit echten Nutzern, kein Screenreader-Test, keine produktiven Schreibvorgänge, keine Aussage über Häufigkeit, reale Berechtigungen einzelner Personen oder tatsächlichen Serving-Erfolg. Unvollständige Testantworten wurden nicht als Produktfehler gewertet. Besonders MLflow, Dateioperationen, Freigaben, Rollback und Kontowiederherstellung brauchen weitere integrierte Tests.
