"""Converte as páginas estáticas de um site em um único arquivo PDF."""

# Importa o módulo usado para receber argumentos pela linha de comando.
import argparse
# Importa funções para escapar textos antes de inseri-los no índice.
import html
# Importa funções para trabalhar com diretórios e arquivos temporários.
import tempfile
# Importa uma fila eficiente, usada durante o rastreamento do site.
from collections import deque
# Importa o analisador de HTML da biblioteca padrão do Python.
from html.parser import HTMLParser
# Importa Path, que facilita a manipulação de caminhos de arquivos.
from pathlib import Path
# Importa tipos que deixam as assinaturas das funções mais fáceis de entender.
from typing import Iterable
# Importa funções para abrir URLs e tratar erros de rede.
from urllib.error import HTTPError, URLError
# Importa funções para juntar, separar e normalizar URLs.
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit
# Importa Request e urlopen para baixar o HTML das páginas.
from urllib.request import Request, urlopen

# Importa o Chromium automatizado que renderizará cada página como um navegador.
from playwright.sync_api import Browser, Page, sync_playwright
# Importa as classes usadas para ler e montar o PDF final.
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject
# Importa cores para estilizar o índice.
from reportlab.lib import colors
# Importa o tamanho de página A4.
from reportlab.lib.pagesizes import A4
# Importa estilos de texto prontos e a unidade milímetro.
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
# Importa os componentes usados para construir o índice.
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

# Define extensões que normalmente não representam páginas HTML.
EXTENSOES_IGNORADAS = {
    ".7z", ".avi", ".css", ".csv", ".doc", ".docx", ".gif", ".gz",
    ".ico", ".jpeg", ".jpg", ".js", ".json", ".mp3", ".mp4", ".mpeg",
    ".pdf", ".png", ".ppt", ".pptx", ".rar", ".rss", ".svg", ".tar",
    ".txt", ".webp", ".xls", ".xlsx", ".xml", ".zip",
}


# Cria um analisador simples que coleta links e o título de uma página HTML.
class AnalisadorDePagina(HTMLParser):
    """Extrai links de tags <a> e o conteúdo da tag <title>."""

    # Inicializa o analisador e seus campos de resultado.
    def __init__(self) -> None:
        # Inicializa o comportamento padrão da classe HTMLParser.
        super().__init__(convert_charrefs=True)
        # Guarda todos os links encontrados na página.
        self.links: list[str] = []
        # Guarda os pedaços de texto encontrados dentro de <title>.
        self.partes_do_titulo: list[str] = []
        # Informa se o analisador está atualmente dentro de uma tag <title>.
        self.dentro_do_titulo = False

    # É chamado automaticamente quando uma tag de abertura é encontrada.
    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        # Marca o início do título quando encontra a tag correspondente.
        if tag.lower() == "title":
            # Ativa a captura dos próximos textos.
            self.dentro_do_titulo = True
        # Ignora tags que não sejam links.
        if tag.lower() != "a":
            # Encerra o processamento desta tag.
            return
        # Percorre os atributos da tag <a>.
        for nome, valor in attrs:
            # Verifica se o atributo é href e possui algum valor.
            if nome.lower() == "href" and valor:
                # Adiciona o endereço encontrado à lista de links.
                self.links.append(valor.strip())

    # É chamado automaticamente quando uma tag de fechamento é encontrada.
    def handle_endtag(self, tag: str) -> None:
        # Verifica se a tag fechada é o título.
        if tag.lower() == "title":
            # Desativa a captura de texto do título.
            self.dentro_do_titulo = False

    # É chamado automaticamente quando o analisador encontra texto.
    def handle_data(self, data: str) -> None:
        # Salva o texto somente quando ele pertence ao título.
        if self.dentro_do_titulo:
            # Adiciona este pedaço para ser unido posteriormente.
            self.partes_do_titulo.append(data)

    # Expõe o título completo como uma propriedade somente de leitura.
    @property
    def titulo(self) -> str:
        # Une os pedaços, remove espaços repetidos e devolve o resultado.
        return " ".join(" ".join(self.partes_do_titulo).split())


# Representa uma página encontrada durante o rastreamento.
class PaginaEncontrada:
    """Armazena a URL e o título de uma página."""

    # Recebe e salva os dados necessários para produzir o PDF e o índice.
    def __init__(self, url: str, titulo: str) -> None:
        # Salva a URL normalizada da página.
        self.url = url
        # Usa a URL como título caso o HTML não possua uma tag <title>.
        self.titulo = titulo or url


# Normaliza uma URL para evitar visitar a mesma página mais de uma vez.
def normalizar_url(url: str) -> str:
    # Remove fragmentos como "#contato", pois eles apontam para a mesma página.
    url_sem_fragmento = urldefrag(url)[0]
    # Separa a URL em protocolo, domínio, caminho e consulta.
    partes = urlsplit(url_sem_fragmento)
    # Converte protocolo e domínio para minúsculas.
    esquema = partes.scheme.lower()
    dominio = partes.netloc.lower()
    # Garante que a URL sempre tenha um caminho.
    caminho = partes.path or "/"
    # Remove uma barra final, exceto quando o caminho é apenas "/".
    if caminho != "/" and caminho.endswith("/"):
        caminho = caminho.rstrip("/")
    # Remonta a URL sem fragmento e preserva os parâmetros de consulta.
    return urlunsplit((esquema, dominio, caminho, partes.query, ""))


# Decide se uma URL parece apontar para uma página HTML do mesmo site.
def url_eh_valida(url: str, dominio_inicial: str) -> bool:
    # Separa os componentes da URL candidata.
    partes = urlsplit(url)
    # Aceita somente páginas acessíveis por HTTP ou HTTPS.
    if partes.scheme not in {"http", "https"}:
        # Rejeita mailto:, tel:, javascript: e outros protocolos.
        return False
    # Limita o rastreamento ao mesmo domínio da URL inicial.
    if partes.netloc.lower() != dominio_inicial:
        # Evita que o programa percorra toda a internet.
        return False
    # Obtém a extensão do caminho, se houver.
    extensao = Path(partes.path).suffix.lower()
    # Rejeita arquivos que claramente não são páginas HTML.
    return extensao not in EXTENSOES_IGNORADAS


# Baixa uma página e devolve seu HTML.
def baixar_html(url: str, timeout: int) -> str | None:
    # Cria uma requisição com um identificador semelhante ao de um navegador.
    requisicao = Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 URLparaPDF/1.0"},
    )
    try:
        # Abre a URL e fecha a conexão automaticamente ao terminar.
        with urlopen(requisicao, timeout=timeout) as resposta:
            # Obtém o tipo de conteúdo retornado pelo servidor.
            tipo = resposta.headers.get_content_type()
            # Ignora respostas que não sejam HTML ou XHTML.
            if tipo not in {"text/html", "application/xhtml+xml"}:
                # Informa ao chamador que este endereço não é uma página.
                return None
            # Descobre a codificação informada pelo servidor ou usa UTF-8.
            codificacao = resposta.headers.get_content_charset() or "utf-8"
            # Lê e converte os bytes recebidos em texto.
            return resposta.read().decode(codificacao, errors="replace")
    # Captura erros HTTP, erros de conexão e tempo esgotado.
    except (HTTPError, URLError, TimeoutError) as erro:
        # Exibe o erro sem interromper o restante do site.
        print(f"[aviso] Não foi possível ler {url}: {erro}")
        # Informa que esta página não pôde ser processada.
        return None


# Percorre os links internos do site usando uma busca em largura.
def descobrir_paginas(
    url_inicial: str, limite: int, timeout: int
) -> list[PaginaEncontrada]:
    # Normaliza a URL fornecida pelo usuário.
    url_inicial = normalizar_url(url_inicial)
    # Extrai o domínio usado para limitar o rastreamento.
    dominio_inicial = urlsplit(url_inicial).netloc.lower()
    # Cria a fila e começa pela página inicial.
    fila: deque[str] = deque([url_inicial])
    # Registra URLs já colocadas na fila para evitar repetições.
    conhecidas = {url_inicial}
    # Guarda as páginas HTML encontradas na ordem da visita.
    paginas: list[PaginaEncontrada] = []

    # Continua até esvaziar a fila ou atingir o limite de segurança.
    while fila and len(paginas) < limite:
        # Retira a próxima URL da fila.
        url_atual = fila.popleft()
        # Mostra o progresso do rastreamento.
        print(f"[busca] {url_atual}")
        # Baixa o conteúdo HTML desta página.
        conteudo = baixar_html(url_atual, timeout)
        # Pula a URL quando não foi possível obter HTML.
        if conteudo is None:
            # Volta ao início do laço e processa a próxima URL.
            continue

        # Cria o analisador que extrairá título e links.
        analisador = AnalisadorDePagina()
        try:
            # Alimenta o analisador com todo o HTML recebido.
            analisador.feed(conteudo)
        # Alguns sites podem conter HTML malformado demais para o analisador.
        except Exception as erro:
            # Exibe o problema e ainda mantém a página na lista.
            print(f"[aviso] HTML parcialmente analisado em {url_atual}: {erro}")
        # Salva a página válida para posterior conversão.
        paginas.append(PaginaEncontrada(url_atual, analisador.titulo))

        # Percorre todos os links encontrados no documento atual.
        for link in analisador.links:
            # Transforma links relativos em endereços absolutos.
            url_absoluta = urljoin(url_atual, link)
            # Normaliza o endereço para facilitar a comparação.
            url_normalizada = normalizar_url(url_absoluta)
            # Ignora links externos, arquivos e protocolos não permitidos.
            if not url_eh_valida(url_normalizada, dominio_inicial):
                # Continua com o próximo link.
                continue
            # Ignora uma página que já esteja na fila ou já tenha sido visitada.
            if url_normalizada in conhecidas:
                # Continua com o próximo link.
                continue
            # Marca a URL antes de enfileirá-la.
            conhecidas.add(url_normalizada)
            # Coloca a nova página no final da fila.
            fila.append(url_normalizada)

    # Devolve todas as páginas HTML encontradas.
    return paginas


# Configura o navegador para gerar um PDF de uma única página.
def gerar_pdf_da_pagina(
    browser: Browser, pagina: PaginaEncontrada, destino: Path, timeout: int
) -> None:
    # Cria uma aba com um tamanho comum de tela desktop.
    aba: Page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        # Abre a URL e espera a estrutura principal da página ficar pronta.
        aba.goto(
            pagina.url,
            wait_until="domcontentloaded",
            timeout=timeout * 1000,
        )
        # Dá uma pequena oportunidade para imagens e fontes terminarem de carregar.
        aba.wait_for_timeout(1000)
        # Emula o estilo de impressão definido pelo próprio site.
        aba.emulate_media(media="print")
        # Gera o PDF em A4, incluindo cores, imagens e planos de fundo.
        aba.pdf(
            path=str(destino),
            format="A4",
            print_background=True,
            margin={
                "top": "12mm",
                "right": "12mm",
                "bottom": "14mm",
                "left": "12mm",
            },
        )
    # Garante que a aba seja fechada mesmo se ocorrer algum erro.
    finally:
        # Fecha a aba e libera sua memória.
        aba.close()


# Gera o PDF que será usado como índice no início do documento final.
def criar_pdf_do_indice(
    paginas: Iterable[PaginaEncontrada], destino: Path, url_inicial: str
) -> None:
    # Cria o documento A4 com margens confortáveis.
    documento = SimpleDocTemplate(
        str(destino),
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title="Índice do site",
    )
    # Carrega estilos básicos fornecidos pelo ReportLab.
    estilos = getSampleStyleSheet()
    # Personaliza a cor e o espaçamento do título principal.
    estilos["Title"].textColor = colors.HexColor("#17365D")
    # Reduz levemente o texto dos itens para caberem URLs longas.
    estilos["BodyText"].fontSize = 9
    # Aumenta o espaço entre as linhas de cada item.
    estilos["BodyText"].leading = 12
    # Cria a lista de elementos que formarão o índice.
    elementos = []
    # Adiciona o título do índice.
    elementos.append(Paragraph("Índice das páginas", estilos["Title"]))
    # Adiciona um pequeno espaço depois do título.
    elementos.append(Spacer(1, 5 * mm))
    # Mostra qual site originou o documento.
    elementos.append(
        Paragraph(
            f"<b>Site:</b> {html.escape(url_inicial)}",
            estilos["BodyText"],
        )
    )
    # Adiciona outro espaço antes da lista.
    elementos.append(Spacer(1, 5 * mm))

    # Percorre as páginas e numera cada item do índice.
    for numero, pagina in enumerate(paginas, start=1):
        # Escapa caracteres especiais para não quebrar a marcação do ReportLab.
        titulo_seguro = html.escape(pagina.titulo)
        # Escapa também a URL exibida abaixo do título.
        url_segura = html.escape(pagina.url, quote=True)
        # Monta um item clicável com número, título e endereço.
        texto = (
            f'<link href="{url_segura}" color="#17365D">'
            f"<b>{numero}. {titulo_seguro}</b></link><br/>"
            f'<link href="{url_segura}" color="#555555">{url_segura}</link>'
        )
        # Adiciona o item ao fluxo do documento.
        elementos.append(Paragraph(texto, estilos["BodyText"]))
        # Separa visualmente este item do próximo.
        elementos.append(Spacer(1, 2.5 * mm))
    # Constrói e grava o PDF do índice.
    documento.build(elementos)


# Converte hyperlinks web em destinos dentro do próprio PDF.
def tornar_links_internos(
    escritor: PdfWriter,
    paginas_de_origem: list[PaginaEncontrada | None],
    destinos_por_url: dict[str, int],
) -> int:
    # Conta as anotações alteradas para informar o resultado ao usuário.
    links_convertidos = 0

    # Percorre cada folha e a página web que a originou.
    for pagina_pdf, pagina_origem in zip(escritor.pages, paginas_de_origem):
        # Obtém as anotações, onde o Chromium e o ReportLab guardam hyperlinks.
        anotacoes = pagina_pdf.get("/Annots", [])
        for referencia in anotacoes:
            anotacao = referencia.get_object()
            acao = anotacao.get("/A")
            # Mantém intocados botões e anotações que não abrem uma URL.
            if not isinstance(acao, DictionaryObject):
                continue
            uri = acao.get("/URI")
            if not uri:
                continue

            # Links do índice já são absolutos; os das páginas também costumam
            # ser, mas urljoin cobre corretamente eventuais endereços relativos.
            base = pagina_origem.url if pagina_origem else next(
                iter(destinos_por_url)
            )
            url_destino = normalizar_url(urljoin(base, str(uri)))
            pagina_destino = destinos_por_url.get(url_destino)
            # URLs externas ou páginas não incluídas continuam abrindo na web.
            if pagina_destino is None:
                continue

            # Substitui a ação URI por uma navegação para a folha correspondente.
            anotacao[NameObject("/A")] = DictionaryObject(
                {
                    NameObject("/S"): NameObject("/GoTo"),
                    NameObject("/D"): ArrayObject(
                        [
                            escritor.pages[pagina_destino].indirect_reference,
                            NameObject("/Fit"),
                        ]
                    ),
                }
            )
            # Evita conflito com uma forma alternativa de destino em PDFs.
            if "/Dest" in anotacao:
                del anotacao["/Dest"]
            links_convertidos += 1

    return links_convertidos


# Une a página inicial, o índice e os demais PDFs em um único arquivo.
def juntar_pdfs(
    indice: Path,
    pdfs_das_paginas: list[Path],
    paginas: list[PaginaEncontrada],
    destino: Path,
) -> None:
    # Cria o escritor que receberá todas as páginas do resultado.
    escritor = PdfWriter()
    # Relaciona cada folha final à página web que gerou seus links.
    paginas_de_origem: list[PaginaEncontrada | None] = []
    # Guarda a página inicial de cada documento para criar os marcadores depois.
    paginas_iniciais: list[int] = []

    # A página inicial do site deve ser a primeira página do documento.
    leitor_inicial = PdfReader(str(pdfs_das_paginas[0]))
    paginas_iniciais.append(0)
    for pagina_pdf in leitor_inicial.pages:
        escritor.add_page(pagina_pdf)
        paginas_de_origem.append(paginas[0])

    # O índice navegável vem imediatamente depois da página inicial completa.
    pagina_inicial_indice = len(escritor.pages)
    leitor_indice = PdfReader(str(indice))
    for pagina_pdf in leitor_indice.pages:
        escritor.add_page(pagina_pdf)
        paginas_de_origem.append(None)

    # Acrescenta as demais páginas do site depois do índice.
    for arquivo_pdf, pagina_site in zip(pdfs_das_paginas[1:], paginas[1:]):
        # Lê o PDF correspondente à página atual do site.
        leitor = PdfReader(str(arquivo_pdf))
        # Guarda o número da primeira folha desta página no documento final.
        pagina_inicial = len(escritor.pages)
        # Registra a posição para uso posterior.
        paginas_iniciais.append(pagina_inicial)
        # Copia todas as folhas, pois uma página web pode ocupar várias folhas A4.
        for pagina_pdf in leitor.pages:
            # Adiciona a folha ao resultado.
            escritor.add_page(pagina_pdf)
            paginas_de_origem.append(pagina_site)

    # Cria o marcador principal somente depois que todas as páginas existem.
    escritor.add_outline_item("Página inicial", 0)
    escritor.add_outline_item("Índice das páginas", pagina_inicial_indice)
    marcador_raiz = escritor.add_outline_item("Páginas do site", 0)
    # Percorre títulos e posições para montar os marcadores clicáveis.
    for pagina_site, pagina_inicial in zip(paginas, paginas_iniciais):
        # Cria um marcador clicável com o título da página.
        escritor.add_outline_item(
            pagina_site.titulo,
            pagina_inicial,
            parent=marcador_raiz,
        )

    # Mapeia cada URL incluída para a primeira folha de sua página no PDF.
    destinos_por_url = {
        normalizar_url(pagina.url): pagina_inicial
        for pagina, pagina_inicial in zip(paginas, paginas_iniciais)
    }
    links_convertidos = tornar_links_internos(
        escritor,
        paginas_de_origem,
        destinos_por_url,
    )

    # Abre o arquivo de saída em modo binário.
    with destino.open("wb") as arquivo_saida:
        # Grava toda a estrutura do PDF no disco.
        escritor.write(arquivo_saida)
    print(f"Links internos convertidos: {links_convertidos}")

# Executa o processo completo de rastrear, renderizar e reunir o site.
def converter_site(
    url: str, saida: Path, limite: int, timeout: int
) -> None:
    # Adiciona https:// quando o usuário informa somente o domínio.
    if "://" not in url:
        # HTTPS é o padrão atual e mais seguro.
        url = f"https://{url}"
    # Normaliza a URL inicial antes de usá-la.
    url = normalizar_url(url)
    # Descobre todas as páginas internas acessíveis por links.
    paginas = descobrir_paginas(url, limite, timeout)
    # Interrompe com uma mensagem clara se nenhuma página foi encontrada.
    if not paginas:
        # Lança um erro que será exibido no terminal.
        raise RuntimeError("Nenhuma página HTML foi encontrada no endereço informado.")

    # Garante que a pasta de saída exista.
    saida.parent.mkdir(parents=True, exist_ok=True)
    # Cria uma pasta temporária que será apagada automaticamente ao final.
    with tempfile.TemporaryDirectory(prefix="url_para_pdf_") as pasta:
        # Converte o caminho temporário em um objeto Path.
        pasta_temporaria = Path(pasta)
        # Define onde o índice provisório será salvo.
        arquivo_indice = pasta_temporaria / "indice.pdf"
        # Gera o PDF provisório do índice.
        criar_pdf_do_indice(paginas, arquivo_indice, url)
        # Prepara a lista de PDFs individuais.
        arquivos_pdf: list[Path] = []

        # Inicializa o Playwright e seus recursos.
        with sync_playwright() as playwright:
            # Abre o Chromium sem uma janela visível.
            navegador = playwright.chromium.launch(headless=True)
            try:
                # Percorre todas as páginas descobertas.
                for numero, pagina in enumerate(paginas, start=1):
                    # Define um nome ordenável para o arquivo temporário.
                    arquivo = pasta_temporaria / f"pagina_{numero:05d}.pdf"
                    # Exibe o progresso da conversão.
                    print(
                        f"[pdf {numero}/{len(paginas)}] "
                        f"{pagina.titulo} - {pagina.url}"
                    )
                    # Renderiza a página atual.
                    gerar_pdf_da_pagina(
                        navegador,
                        pagina,
                        arquivo,
                        timeout,
                    )
                    # Registra o arquivo criado para a etapa de união.
                    arquivos_pdf.append(arquivo)
            # Garante que o processo do navegador seja encerrado.
            finally:
                # Fecha o Chromium.
                navegador.close()

        # Junta índice e páginas no arquivo solicitado pelo usuário.
        juntar_pdfs(
            arquivo_indice,
            arquivos_pdf,
            paginas,
            saida,
        )

    # Exibe a localização absoluta do resultado.
    print(f"\nConcluído: {saida.resolve()}")
    # Exibe também a quantidade total de páginas do site processadas.
    print(f"Páginas do site incluídas: {len(paginas)}")


# Configura os argumentos aceitos pelo programa no terminal.
def criar_argumentos() -> argparse.Namespace:
    # Cria o analisador e descreve o objetivo do programa.
    parser = argparse.ArgumentParser(
        description=(
            "Transforma as páginas HTML internas de um site em um único PDF."
        )
    )
    # Adiciona o endereço inicial como argumento obrigatório.
    parser.add_argument(
        "url",
        help="URL inicial, por exemplo: https://exemplo.com",
    )
    # Adiciona o caminho do arquivo final como opção.
    parser.add_argument(
        "-o",
        "--saida",
        type=Path,
        default=Path("site_completo.pdf"),
        help="Arquivo PDF de saída (padrão: site_completo.pdf).",
    )
    # Adiciona um limite para impedir rastreamentos acidentalmente enormes.
    parser.add_argument(
        "--limite",
        type=int,
        default=100,
        help="Máximo de páginas que serão processadas (padrão: 100).",
    )
    # Permite configurar o tempo máximo de espera por página.
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="Tempo máximo por requisição, em segundos (padrão: 30).",
    )
    # Analisa o que foi digitado e devolve os valores.
    return parser.parse_args()


# Este bloco é executado somente quando o arquivo é chamado diretamente.
if __name__ == "__main__":
    # Lê os argumentos fornecidos pelo usuário.
    argumentos = criar_argumentos()
    # Valida se o limite informado é positivo.
    if argumentos.limite < 1:
        # Encerra com uma mensagem útil em vez de falhar silenciosamente.
        raise SystemExit("--limite deve ser maior que zero.")
    # Valida se o tempo máximo informado é positivo.
    if argumentos.timeout < 1:
        # Encerra com uma mensagem útil.
        raise SystemExit("--timeout deve ser maior que zero.")
    # Inicia a conversão usando os valores recebidos.
    converter_site(
        argumentos.url,
        argumentos.saida,
        argumentos.limite,
        argumentos.timeout,
    )
