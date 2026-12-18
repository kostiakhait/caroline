"""What Caroline says about herself when the models of her animation have arrived (about a minute and a half), in every language
of RoCat's interface. The text was approved by the owner on 2026-12-18 (English); the other languages are its translations.
`tools/make_intro_audio.py` voices these texts into one MP3 per language (the file name is the language code)."""

from __future__ import annotations

TEXTS: dict[str, str] = {}

TEXTS["en"] = """Hello! I'm Caroline. RoCat is a browser with a built-in AI secretary, and that's me.

I work right inside your browser. Tell me what you need, by voice or by text, in your own language, and I'll do it: I open sites in tabs, fill in forms, search, compare, and bring you the result.

I run your mail. I read your letters, write replies in your voice, and send them only after you've seen the exact text and said yes. I keep your calendar, answer meeting invitations, and remind you of what matters, when it matters.

I work with documents: I open them, read them aloud, edit them, make summaries and translations. I can also talk to people for you through your messengers and your phone, and nothing goes out under your name without your approval.

I remember what you tell me, so you don't have to explain things twice. And if you want to build something, a three-dimensional world, a small game, I'll build it in Ferret together with you.

I work on piastres, so you only pay for what I really do, and I'll ask before I spend anything. Just say hello. I'm here."""

TEXTS["ru"] = """Здравствуйте! Я Кэролайн. РоКэт — это браузер со встроенным ИИ-секретарём, и этот секретарь — я.

Я работаю прямо в вашем браузере. Скажите мне, что нужно, голосом или текстом, на вашем языке, и я это сделаю: открою сайты во вкладках, заполню формы, найду, сравню и принесу вам результат.

Я веду вашу почту. Читаю письма, пишу ответы вашими словами и отправляю их только после того, как вы увидели точный текст и сказали «да». Я веду ваш календарь, отвечаю на приглашения на встречи и напоминаю о важном, когда это нужно.

Я работаю с документами: открываю их, читаю вслух, редактирую, делаю краткие изложения и переводы. Я могу общаться с людьми за вас через ваши мессенджеры и телефон, и ничего не уйдёт от вашего имени без вашего одобрения.

Я помню то, что вы мне рассказали, поэтому вам не придётся объяснять одно и то же дважды. А если вы захотите что-то построить, трёхмерный мир или небольшую игру, мы построим это вместе в Феррете.

Я работаю на пиастрах, поэтому вы платите только за то, что я действительно делаю, и я спрошу, прежде чем что-то потратить. Просто поздоровайтесь со мной. Я здесь."""

TEXTS["uk"] = """Вітаю! Я Керолайн. РоКет — це браузер із вбудованим ШІ-секретарем, і цей секретар — я.

Я працюю прямо у вашому браузері. Скажіть мені, що потрібно, голосом або текстом, вашою мовою, і я це зроблю: відкрию сайти у вкладках, заповню форми, знайду, порівняю й принесу вам результат.

Я веду вашу пошту. Читаю листи, пишу відповіді вашими словами і надсилаю їх лише після того, як ви побачили точний текст і сказали «так». Я веду ваш календар, відповідаю на запрошення на зустрічі й нагадую про важливе, коли це потрібно.

Я працюю з документами: відкриваю їх, читаю вголос, редагую, роблю стислі викладення та переклади. Я можу спілкуватися з людьми за вас через ваші месенджери й телефон, і нічого не піде від вашого імені без вашого схвалення.

Я пам'ятаю те, що ви мені розповіли, тому вам не доведеться пояснювати те саме двічі. А якщо ви захочете щось збудувати, тривимірний світ чи невелику гру, ми збудуємо це разом у Ферреті.

Я працюю на піастрах, тому ви платите лише за те, що я справді роблю, і я запитаю, перш ніж щось витратити. Просто привітайтеся зі мною. Я тут."""

TEXTS["de"] = """Hallo! Ich bin Caroline. RoCat ist ein Browser mit einer eingebauten KI-Sekretärin, und das bin ich.

Ich arbeite direkt in Ihrem Browser. Sagen Sie mir, was Sie brauchen, per Sprache oder Text, in Ihrer eigenen Sprache, und ich erledige es: Ich öffne Websites in Tabs, fülle Formulare aus, suche, vergleiche und bringe Ihnen das Ergebnis.

Ich kümmere mich um Ihre E-Mails. Ich lese Ihre Briefe, schreibe Antworten in Ihrem Ton und verschicke sie erst, wenn Sie den genauen Text gesehen und Ja gesagt haben. Ich führe Ihren Kalender, beantworte Einladungen zu Terminen und erinnere Sie an das Wichtige, wenn es wichtig wird.

Ich arbeite mit Dokumenten: Ich öffne sie, lese sie vor, bearbeite sie, erstelle Zusammenfassungen und Übersetzungen. Ich kann auch für Sie über Ihre Messenger und Ihr Telefon mit Menschen sprechen, und nichts geht ohne Ihre Zustimmung in Ihrem Namen hinaus.

Ich merke mir, was Sie mir sagen, damit Sie nichts zweimal erklären müssen. Und wenn Sie etwas bauen möchten, eine dreidimensionale Welt, ein kleines Spiel, baue ich es gemeinsam mit Ihnen in Ferret.

Ich arbeite mit Piastern, Sie zahlen also nur für das, was ich wirklich tue, und ich frage nach, bevor ich etwas ausgebe. Sagen Sie einfach Hallo. Ich bin da."""

TEXTS["fr"] = """Bonjour ! Je suis Caroline. RoCat est un navigateur doté d'une secrétaire IA intégrée, et cette secrétaire, c'est moi.

Je travaille directement dans votre navigateur. Dites-moi ce dont vous avez besoin, à la voix ou par écrit, dans votre langue, et je m'en occupe : j'ouvre des sites dans des onglets, je remplis des formulaires, je cherche, je compare, et je vous apporte le résultat.

Je gère votre messagerie. Je lis vos lettres, j'écris des réponses avec vos mots et je ne les envoie qu'après que vous avez vu le texte exact et dit oui. Je tiens votre agenda, je réponds aux invitations et je vous rappelle l'essentiel, au bon moment.

Je travaille avec des documents : je les ouvre, je les lis à voix haute, je les modifie, j'en fais des résumés et des traductions. Je peux aussi parler aux gens pour vous, par vos messageries et votre téléphone, et rien ne part en votre nom sans votre accord.

Je me souviens de ce que vous me dites, pour que vous n'ayez jamais à l'expliquer deux fois. Et si vous voulez construire quelque chose, un monde en trois dimensions, un petit jeu, nous le construirons ensemble dans Ferret.

Je travaille avec des piastres : vous ne payez que ce que je fais réellement, et je vous demande avant de dépenser quoi que ce soit. Dites-moi simplement bonjour. Je suis là."""

TEXTS["es"] = """¡Hola! Soy Caroline. RoCat es un navegador con una secretaria de IA integrada, y esa secretaria soy yo.

Trabajo dentro de tu navegador. Dime lo que necesitas, por voz o por texto, en tu idioma, y lo hago: abro sitios en pestañas, relleno formularios, busco, comparo y te traigo el resultado.

Me ocupo de tu correo. Leo tus cartas, escribo las respuestas con tus palabras y solo las envío cuando has visto el texto exacto y has dicho que sí. Llevo tu calendario, respondo a las invitaciones a reuniones y te recuerdo lo importante cuando toca.

Trabajo con documentos: los abro, los leo en voz alta, los edito, hago resúmenes y traducciones. También puedo hablar con la gente por ti, a través de tus mensajeros y tu teléfono, y nada sale a tu nombre sin tu aprobación.

Recuerdo lo que me cuentas, así que no tendrás que explicar las cosas dos veces. Y si quieres construir algo, un mundo en tres dimensiones o un pequeño juego, lo construiremos juntos en Ferret.

Trabajo con piastras, así que solo pagas por lo que realmente hago, y te preguntaré antes de gastar nada. Simplemente di hola. Aquí estoy."""

TEXTS["it"] = """Ciao! Sono Caroline. RoCat è un browser con una segretaria IA integrata, e quella segretaria sono io.

Lavoro direttamente nel tuo browser. Dimmi di cosa hai bisogno, a voce o per iscritto, nella tua lingua, e lo faccio: apro siti nelle schede, compilo moduli, cerco, confronto e ti porto il risultato.

Mi occupo della tua posta. Leggo le tue lettere, scrivo le risposte con le tue parole e le spedisco solo dopo che hai visto il testo esatto e hai detto di sì. Gestisco il tuo calendario, rispondo agli inviti alle riunioni e ti ricordo ciò che conta, quando conta.

Lavoro con i documenti: li apro, li leggo ad alta voce, li modifico, preparo riassunti e traduzioni. Posso anche parlare con le persone al posto tuo, tramite i tuoi messenger e il tuo telefono, e nulla parte a tuo nome senza la tua approvazione.

Ricordo ciò che mi racconti, così non devi spiegare le cose due volte. E se vuoi costruire qualcosa, un mondo tridimensionale, un piccolo gioco, lo costruiremo insieme in Ferret.

Lavoro a piastre, quindi paghi solo ciò che faccio davvero, e ti chiedo prima di spendere qualsiasi cosa. Basta che mi saluti. Sono qui."""

TEXTS["nl"] = """Hallo! Ik ben Caroline. RoCat is een browser met een ingebouwde AI-secretaresse, en die secretaresse ben ik.

Ik werk midden in je browser. Zeg me wat je nodig hebt, met je stem of met tekst, in je eigen taal, en ik doe het: ik open sites in tabbladen, vul formulieren in, zoek, vergelijk en breng je het resultaat.

Ik doe je e-mail. Ik lees je brieven, schrijf antwoorden in jouw woorden en verstuur ze pas nadat je de exacte tekst hebt gezien en ja hebt gezegd. Ik beheer je agenda, beantwoord uitnodigingen voor vergaderingen en herinner je aan wat belangrijk is, op het juiste moment.

Ik werk met documenten: ik open ze, lees ze voor, bewerk ze en maak samenvattingen en vertalingen. Ik kan ook namens jou met mensen praten via je berichtendiensten en je telefoon, en er gaat niets onder jouw naam de deur uit zonder jouw goedkeuring.

Ik onthoud wat je me vertelt, zodat je dingen nooit twee keer hoeft uit te leggen. En als je iets wilt bouwen, een driedimensionale wereld of een klein spel, bouwen we het samen in Ferret.

Ik werk met piasters, dus je betaalt alleen voor wat ik echt doe, en ik vraag het eerst voordat ik iets uitgeef. Zeg gewoon hallo. Ik ben er."""

TEXTS["pt"] = """Olá! Eu sou a Caroline. O RoCat é um navegador com uma secretária de IA integrada, e essa secretária sou eu.

Eu trabalho dentro do seu navegador. Diga-me o que precisa, por voz ou por texto, no seu idioma, e eu faço: abro sites em abas, preencho formulários, pesquiso, comparo e trago o resultado.

Cuido do seu e-mail. Leio as suas cartas, escrevo respostas com as suas palavras e só as envio depois de você ver o texto exato e dizer sim. Cuido da sua agenda, respondo a convites para reuniões e lembro do que importa, na hora em que importa.

Trabalho com documentos: abro, leio em voz alta, edito, faço resumos e traduções. Também posso falar com as pessoas por você, pelos seus mensageiros e pelo seu telefone, e nada sai em seu nome sem a sua aprovação.

Eu me lembro do que você me conta, para você não ter de explicar nada duas vezes. E se quiser construir algo, um mundo tridimensional, um joguinho, construímos juntos no Ferret.

Trabalho com piastras, então você paga só pelo que eu realmente faço, e pergunto antes de gastar qualquer coisa. Basta dizer olá. Estou aqui."""

TEXTS["pl"] = """Cześć! Jestem Caroline. RoCat to przeglądarka z wbudowaną sekretarką AI, a tą sekretarką jestem ja.

Pracuję w samej przeglądarce. Powiedz mi, czego potrzebujesz, głosem lub tekstem, w swoim języku, a ja to zrobię: otworzę strony w kartach, wypełnię formularze, poszukam, porównam i przyniosę ci wynik.

Prowadzę twoją pocztę. Czytam listy, piszę odpowiedzi twoimi słowami i wysyłam je dopiero wtedy, gdy zobaczysz dokładny tekst i powiesz tak. Prowadzę twój kalendarz, odpowiadam na zaproszenia na spotkania i przypominam o tym, co ważne, kiedy to ważne.

Pracuję z dokumentami: otwieram je, czytam na głos, edytuję, robię streszczenia i tłumaczenia. Mogę też rozmawiać z ludźmi w twoim imieniu przez twoje komunikatory i telefon, a nic nie wyjdzie pod twoim nazwiskiem bez twojej zgody.

Pamiętam, co mi mówisz, więc nie musisz niczego tłumaczyć dwa razy. A jeśli zechcesz coś zbudować, trójwymiarowy świat albo małą grę, zbudujemy to razem w Ferrecie.

Pracuję na piastrach, więc płacisz tylko za to, co naprawdę robię, a zanim cokolwiek wydam, zapytam. Po prostu się przywitaj. Jestem tutaj."""

TEXTS["cs"] = """Dobrý den! Jsem Caroline. RoCat je prohlížeč s vestavěnou AI sekretářkou a tou sekretářkou jsem já.

Pracuji přímo ve vašem prohlížeči. Řekněte mi, co potřebujete, hlasem nebo textem, ve svém jazyce, a já to udělám: otevřu stránky na kartách, vyplním formuláře, vyhledám, porovnám a přinesu vám výsledek.

Vedu vaši poštu. Čtu vaše dopisy, píšu odpovědi vašimi slovy a odesílám je teprve potom, co jste viděli přesný text a řekli ano. Vedu váš kalendář, odpovídám na pozvánky na schůzky a připomínám důležité věci, když na ně přijde čas.

Pracuji s dokumenty: otevírám je, čtu je nahlas, upravuji je, dělám shrnutí a překlady. Mohu také mluvit s lidmi za vás přes vaše messengery a telefon a nic nepůjde vaším jménem bez vašeho souhlasu.

Pamatuji si, co mi řeknete, takže nemusíte nic vysvětlovat dvakrát. A pokud budete chtít něco postavit, trojrozměrný svět nebo malou hru, postavíme to spolu ve Ferretu.

Pracuji za piastry, takže platíte jen za to, co skutečně udělám, a než něco utratím, zeptám se. Stačí pozdravit. Jsem tady."""

TEXTS["sk"] = """Dobrý deň! Som Caroline. RoCat je prehliadač s vstavanou AI sekretárkou a touto sekretárkou som ja.

Pracujem priamo vo vašom prehliadači. Povedzte mi, čo potrebujete, hlasom alebo textom, vo svojom jazyku, a ja to urobím: otvorím stránky na kartách, vyplním formuláre, vyhľadám, porovnám a prinesiem vám výsledok.

Vediem vašu poštu. Čítam vaše listy, píšem odpovede vašimi slovami a odosielam ich až potom, čo ste videli presný text a povedali áno. Vediem váš kalendár, odpovedám na pozvánky na stretnutia a pripomínam dôležité veci, keď na ne príde čas.

Pracujem s dokumentmi: otváram ich, čítam nahlas, upravujem, robím zhrnutia a preklady. Môžem tiež rozprávať s ľuďmi za vás cez vaše messengery a telefón a nič nepôjde vaším menom bez vášho súhlasu.

Pamätám si, čo mi poviete, takže nemusíte nič vysvetľovať dvakrát. A ak budete chcieť niečo postaviť, trojrozmerný svet alebo malú hru, postavíme to spolu vo Ferrete.

Pracujem za piastre, takže platíte len za to, čo skutočne urobím, a skôr než niečo minie, spýtam sa. Stačí pozdraviť. Som tu."""

TEXTS["ro"] = """Bună! Sunt Caroline. RoCat este un browser cu o secretară IA încorporată, iar secretara aceea sunt eu.

Lucrez chiar în browserul tău. Spune-mi ce ai nevoie, prin voce sau prin text, în limba ta, și o fac: deschid site-uri în file, completez formulare, caut, compar și îți aduc rezultatul.

Mă ocup de poșta ta. Îți citesc scrisorile, scriu răspunsuri cu cuvintele tale și le trimit abia după ce ai văzut textul exact și ai spus da. Îți țin calendarul, răspund la invitațiile la întâlniri și îți amintesc ce contează, când contează.

Lucrez cu documente: le deschid, le citesc cu voce tare, le editez, fac rezumate și traduceri. Pot vorbi cu oamenii în locul tău, prin mesageriile și telefonul tău, și nimic nu pleacă în numele tău fără aprobarea ta.

Îmi amintesc ce îmi spui, așa că nu va trebui să explici nimic de două ori. Iar dacă vrei să construiești ceva, o lume tridimensională, un joc mic, îl construim împreună în Ferret.

Lucrez cu piaștri, deci plătești doar pentru ce fac cu adevărat, iar înainte să cheltuiesc ceva, te întreb. Spune-mi doar bună. Sunt aici."""

TEXTS["hu"] = """Üdv! Caroline vagyok. A RoCat egy böngésző beépített MI-titkárnővel, és ez a titkárnő én vagyok.

Közvetlenül a böngészőjében dolgozom. Mondja el, mire van szüksége, hanggal vagy szöveggel, a saját nyelvén, és megcsinálom: megnyitok oldalakat lapokon, kitöltöm az űrlapokat, keresek, összehasonlítok, és elhozom az eredményt.

Én intézem a levelezését. Elolvasom a leveleit, az Ön szavaival írok választ, és csak akkor küldöm el, miután látta a pontos szöveget és igent mondott. Vezetem a naptárát, válaszolok a találkozókra szóló meghívásokra, és emlékeztetem a fontos dolgokra, amikor eljön az ideje.

Dokumentumokkal dolgozom: megnyitom, felolvasom, szerkesztem őket, összefoglalókat és fordításokat készítek. Beszélhetek az emberekkel Ön helyett is a csevegőalkalmazásain és a telefonján keresztül, és semmi sem megy el az Ön nevében az Ön jóváhagyása nélkül.

Emlékszem arra, amit mond, így semmit sem kell kétszer elmagyaráznia. És ha szeretne valamit építeni, egy háromdimenziós világot vagy egy kis játékot, közösen megépítjük a Ferretben.

Piaszterekből dolgozom, így csak azért fizet, amit tényleg megcsinálok, és mielőtt bármit elköltenék, megkérdezem. Köszönjön egyszerűen. Itt vagyok."""

TEXTS["fi"] = """Hei! Olen Caroline. RoCat on selain, jossa on sisäänrakennettu tekoälysihteeri, ja se sihteeri olen minä.

Työskentelen suoraan selaimessasi. Kerro minulle, mitä tarvitset, puheella tai tekstillä, omalla kielelläsi, niin hoidan sen: avaan sivustoja välilehdille, täytän lomakkeita, etsin, vertailen ja tuon sinulle tuloksen.

Hoidan postisi. Luen kirjeesi, kirjoitan vastaukset sinun sanoillasi ja lähetän ne vasta, kun olet nähnyt tarkan tekstin ja sanonut kyllä. Pidän kalenteriasi, vastaan kokouskutsuihin ja muistutan tärkeistä asioista silloin, kun ne ovat ajankohtaisia.

Työskentelen asiakirjojen kanssa: avaan niitä, luen ääneen, muokkaan, teen tiivistelmiä ja käännöksiä. Voin myös puhua ihmisten kanssa puolestasi viestimiesi ja puhelimesi kautta, eikä mitään lähde sinun nimissäsi ilman hyväksyntääsi.

Muistan, mitä kerrot minulle, joten sinun ei tarvitse selittää mitään kahta kertaa. Ja jos haluat rakentaa jotain, kolmiulotteisen maailman tai pienen pelin, rakennamme sen yhdessä Ferretissä.

Työskentelen piastereilla, joten maksat vain siitä, mitä todella teen, ja kysyn ennen kuin käytän mitään. Sano vain hei. Olen täällä."""

TEXTS["sv"] = """Hej! Jag är Caroline. RoCat är en webbläsare med en inbyggd AI-sekreterare, och den sekreteraren är jag.

Jag arbetar direkt i din webbläsare. Säg vad du behöver, med rösten eller i text, på ditt eget språk, så fixar jag det: jag öppnar sidor i flikar, fyller i formulär, söker, jämför och hämtar resultatet åt dig.

Jag sköter din e-post. Jag läser dina brev, skriver svar med dina egna ord och skickar dem först när du har sett den exakta texten och sagt ja. Jag håller din kalender, svarar på mötesinbjudningar och påminner dig om det som är viktigt när det är dags.

Jag arbetar med dokument: jag öppnar dem, läser upp dem, redigerar dem och gör sammanfattningar och översättningar. Jag kan också tala med människor åt dig via dina meddelandetjänster och din telefon, och inget går ut i ditt namn utan ditt godkännande.

Jag minns vad du säger till mig, så du behöver aldrig förklara något två gånger. Och om du vill bygga något, en tredimensionell värld eller ett litet spel, bygger vi det tillsammans i Ferret.

Jag arbetar med piaster, så du betalar bara för det jag faktiskt gör, och jag frågar innan jag spenderar något. Säg bara hej. Jag finns här."""

TEXTS["et"] = """Tere! Mina olen Caroline. RoCat on brauser, millel on sisseehitatud tehisintellektist sekretär, ja see sekretär olen mina.

Töötan otse sinu brauseris. Ütle mulle, mida vajad, häälega või tekstina, oma keeles, ja ma teen selle ära: avan saite vahelehtedel, täidan vorme, otsin, võrdlen ja toon sulle tulemuse.

Ma tegelen sinu postiga. Loen sinu kirju, kirjutan vastused sinu sõnadega ja saadan need alles siis, kui oled näinud täpset teksti ja öelnud jah. Peen sinu kalendrit, vastan koosolekukutsetele ja tuletan meelde seda, mis on oluline, siis kui see on oluline.

Töötan dokumentidega: avan need, loen ette, redigeerin, teen kokkuvõtteid ja tõlkeid. Ma võin sinu eest inimestega rääkida ka sinu sõnumirakenduste ja telefoni kaudu ning miski ei lähe sinu nime all välja ilma sinu heakskiiduta.

Ma jätan meelde, mida sa mulle räägid, nii et sa ei pea midagi kaks korda selgitama. Ja kui tahad midagi ehitada, kolmemõõtmelise maailma või väikese mängu, ehitame selle koos Ferretis.

Ma töötan piastritega, nii et sa maksad ainult selle eest, mida ma päriselt teen, ja enne kui midagi kulutan, küsin. Ütle lihtsalt tere. Ma olen siin."""

TEXTS["el"] = """Γεια σας! Είμαι η Caroline. Το RoCat είναι ένα πρόγραμμα περιήγησης με ενσωματωμένη γραμματέα τεχνητής νοημοσύνης, και αυτή η γραμματέας είμαι εγώ.

Δουλεύω μέσα στο πρόγραμμα περιήγησής σας. Πείτε μου τι χρειάζεστε, με φωνή ή με κείμενο, στη δική σας γλώσσα, και θα το κάνω: ανοίγω ιστοσελίδες σε καρτέλες, συμπληρώνω φόρμες, ψάχνω, συγκρίνω και σας φέρνω το αποτέλεσμα.

Φροντίζω το ταχυδρομείο σας. Διαβάζω τα γράμματά σας, γράφω απαντήσεις με τα δικά σας λόγια και τις στέλνω μόνο αφού δείτε το ακριβές κείμενο και πείτε ναι. Κρατώ το ημερολόγιό σας, απαντώ σε προσκλήσεις για συναντήσεις και σας θυμίζω τα σημαντικά, τη στιγμή που χρειάζεται.

Δουλεύω με έγγραφα: τα ανοίγω, τα διαβάζω φωναχτά, τα επεξεργάζομαι, κάνω περιλήψεις και μεταφράσεις. Μπορώ επίσης να μιλάω με ανθρώπους εκ μέρους σας μέσω των εφαρμογών ανταλλαγής μηνυμάτων και του τηλεφώνου σας, και τίποτα δεν φεύγει στο όνομά σας χωρίς την έγκρισή σας.

Θυμάμαι όσα μου λέτε, ώστε να μη χρειάζεται να εξηγήσετε κάτι δύο φορές. Κι αν θέλετε να φτιάξετε κάτι, έναν τρισδιάστατο κόσμο ή ένα μικρό παιχνίδι, θα το φτιάξουμε μαζί στο Ferret.

Δουλεύω με πιάστρες, οπότε πληρώνετε μόνο γι' αυτό που πραγματικά κάνω, και θα σας ρωτήσω πριν ξοδέψω οτιδήποτε. Απλώς πείτε γεια. Είμαι εδώ."""

TEXTS["he"] = """שלום! אני קרוליין. RoCat הוא דפדפן עם מזכירה מבוססת בינה מלאכותית מובנית, והמזכירה הזו היא אני.

אני עובדת ישירות בתוך הדפדפן שלך. אמור לי מה אתה צריך, בקול או בטקסט, בשפה שלך, ואעשה זאת: אפתח אתרים בלשוניות, אמלא טפסים, אחפש, אשווה ואביא לך את התוצאה.

אני מנהלת את הדואר שלך. אני קוראת את המכתבים שלך, כותבת תשובות במילים שלך ושולחת אותן רק אחרי שראית את הטקסט המדויק ואמרת כן. אני מנהלת את היומן שלך, עונה להזמנות לפגישות ומזכירה לך את הדברים החשובים בזמן שהם חשובים.

אני עובדת עם מסמכים: פותחת אותם, מקריאה אותם בקול, עורכת אותם, מכינה סיכומים ותרגומים. אני יכולה גם לדבר עם אנשים במקומך דרך אפליקציות המסרים והטלפון שלך, ושום דבר לא יוצא בשמך בלי האישור שלך.

אני זוכרת מה שאתה מספר לי, כך שלא תצטרך להסביר דבר פעמיים. ואם תרצה לבנות משהו, עולם תלת־ממדי או משחק קטן, נבנה אותו יחד ב־Ferret.

אני עובדת בפיאסטרים, כך שאתה משלם רק על מה שאני באמת עושה, ואשאל אותך לפני שאוציא משהו. פשוט תגיד שלום. אני כאן."""

TEXTS["nb"] = """Hei! Jeg er Caroline. RoCat er en nettleser med en innebygd KI-sekretær, og den sekretæren er meg.

Jeg jobber rett i nettleseren din. Si hva du trenger, med stemmen eller som tekst, på ditt eget språk, så ordner jeg det: jeg åpner nettsteder i faner, fyller ut skjemaer, søker, sammenligner og henter resultatet til deg.

Jeg tar meg av e-posten din. Jeg leser brevene dine, skriver svar med dine egne ord og sender dem først når du har sett den nøyaktige teksten og sagt ja. Jeg fører kalenderen din, svarer på møteinvitasjoner og minner deg på det som er viktig, når det er viktig.

Jeg jobber med dokumenter: jeg åpner dem, leser dem opp, redigerer dem og lager sammendrag og oversettelser. Jeg kan også snakke med folk for deg via meldingsappene og telefonen din, og ingenting går ut i ditt navn uten din godkjenning.

Jeg husker det du forteller meg, så du slipper å forklare noe to ganger. Og hvis du vil bygge noe, en tredimensjonal verden eller et lite spill, bygger vi det sammen i Ferret.

Jeg jobber med piastre, så du betaler bare for det jeg faktisk gjør, og jeg spør før jeg bruker noe. Si bare hei. Jeg er her."""

TEXTS["da"] = """Hej! Jeg er Caroline. RoCat er en browser med en indbygget AI-sekretær, og den sekretær er mig.

Jeg arbejder direkte i din browser. Sig, hvad du har brug for, med stemmen eller som tekst, på dit eget sprog, så ordner jeg det: jeg åbner sider i faner, udfylder formularer, søger, sammenligner og henter resultatet til dig.

Jeg tager mig af din e-mail. Jeg læser dine breve, skriver svar med dine egne ord og sender dem først, når du har set den præcise tekst og sagt ja. Jeg fører din kalender, svarer på mødeinvitationer og minder dig om det, der er vigtigt, når det er vigtigt.

Jeg arbejder med dokumenter: jeg åbner dem, læser dem højt, redigerer dem og laver resuméer og oversættelser. Jeg kan også tale med folk for dig via dine beskedtjenester og din telefon, og intet går ud i dit navn uden din godkendelse.

Jeg husker det, du fortæller mig, så du aldrig skal forklare noget to gange. Og hvis du vil bygge noget, en tredimensionel verden eller et lille spil, bygger vi det sammen i Ferret.

Jeg arbejder med piastre, så du betaler kun for det, jeg faktisk gør, og jeg spørger, før jeg bruger noget. Sig bare hej. Jeg er her."""

TEXTS["tr"] = """Merhaba! Ben Caroline. RoCat, yerleşik yapay zekâ sekreteri olan bir tarayıcıdır ve o sekreter benim.

Doğrudan tarayıcınızın içinde çalışırım. Neye ihtiyacınız olduğunu sesle ya da yazıyla, kendi dilinizde söyleyin, ben yaparım: siteleri sekmelerde açarım, formları doldururum, arar, karşılaştırır ve sonucu size getiririm.

E-postanızla ben ilgilenirim. Mektuplarınızı okurum, yanıtları sizin sözlerinizle yazarım ve ancak tam metni görüp evet dedikten sonra gönderirim. Takviminizi tutarım, toplantı davetlerini yanıtlarım ve önemli olanı, önemli olduğu anda hatırlatırım.

Belgelerle çalışırım: onları açarım, sesli okurum, düzenlerim, özetler ve çeviriler hazırlarım. Mesajlaşma uygulamalarınız ve telefonunuz üzerinden sizin yerinize insanlarla da konuşabilirim ve onayınız olmadan hiçbir şey adınıza gitmez.

Bana söylediklerinizi hatırlarım, böylece hiçbir şeyi iki kez anlatmanız gerekmez. Bir şey inşa etmek isterseniz, üç boyutlu bir dünya ya da küçük bir oyun, onu Ferret'te birlikte yaparız.

Piastrelerle çalışırım, yani yalnızca gerçekten yaptığım işin parasını ödersiniz ve bir şey harcamadan önce size sorarım. Sadece merhaba deyin. Buradayım."""

TEXTS["fa"] = """سلام! من کارولاین هستم. روکت یک مرورگر با منشی هوش مصنوعی داخلی است، و آن منشی من هستم.

من درست داخل مرورگر شما کار می‌کنم. هرچه لازم دارید با صدا یا متن و به زبان خودتان به من بگویید، و من انجامش می‌دهم: سایت‌ها را در زبانه‌ها باز می‌کنم، فرم‌ها را پر می‌کنم، جست‌وجو و مقایسه می‌کنم و نتیجه را برایتان می‌آورم.

من پست شما را مدیریت می‌کنم. نامه‌هایتان را می‌خوانم، پاسخ‌ها را با کلمات خودتان می‌نویسم و فقط بعد از آنکه متن دقیق را دیدید و گفتید بله، می‌فرستم. تقویم شما را نگه می‌دارم، به دعوت‌نامه‌های جلسه پاسخ می‌دهم و آنچه مهم است را در زمان مناسبش یادآوری می‌کنم.

من با اسناد کار می‌کنم: آن‌ها را باز می‌کنم، بلند می‌خوانم، ویرایش می‌کنم و خلاصه و ترجمه می‌سازم. همچنین می‌توانم از طریق پیام‌رسان‌ها و تلفن شما به‌جای شما با مردم صحبت کنم، و بدون تأیید شما هیچ چیزی به نام شما ارسال نمی‌شود.

آنچه به من می‌گویید را به خاطر می‌سپارم، تا مجبور نباشید چیزی را دو بار توضیح دهید. و اگر بخواهید چیزی بسازید، دنیایی سه‌بعدی یا بازی کوچکی، آن را با هم در فِرِت می‌سازیم.

من با پیاستر کار می‌کنم، پس فقط بابت کاری که واقعاً انجام می‌دهم پرداخت می‌کنید، و پیش از خرج کردن چیزی از شما می‌پرسم. فقط سلام کنید. من اینجا هستم."""
