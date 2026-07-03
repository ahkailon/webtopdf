# URL para PDF

Este programa percorre os links HTML internos de um site, transforma cada
página em PDF e cria um único documento contendo:

- a página inicial do site no começo do documento;
- um índice visível e clicável logo depois da página inicial;
- todas as páginas encontradas, renderizadas pelo Chromium;
- links internos que navegam dentro do PDF, sem voltar ao site na web;
- marcadores clicáveis na barra lateral do leitor de PDF.

## Instalação

É necessário ter Python 3.10 ou mais recente.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m playwright install chromium
```

O último comando baixa o Chromium utilizado para renderizar as páginas.

## Uso

```powershell
python url_para_pdf.py https://exemplo.com -o exemplo.pdf
```

Para alterar o máximo de páginas e o tempo de espera:

```powershell
python url_para_pdf.py https://exemplo.com `
  -o exemplo.pdf `
  --limite 250 `
  --timeout 45
```

Use `--help` para ver todas as opções:

```powershell
python url_para_pdf.py --help
```

## Como o programa decide quais páginas incluir

O rastreador começa na URL informada e segue links encontrados em tags `<a>`.
Ele inclui somente URLs HTTP/HTTPS do mesmo domínio e ignora imagens, scripts,
arquivos compactados, documentos e outras extensões que não são páginas HTML.

Parâmetros de consulta, como `?pagina=2`, são preservados. Fragmentos, como
`#contato`, são removidos porque normalmente apontam apenas para outra parte da
mesma página.

## Observações

- O site precisa estar acessível sem login.
- O programa considera páginas descobertas por links HTML. Páginas órfãs, que
  não possuem nenhum link apontando para elas, não podem ser descobertas.
- Respeite os termos de uso, o `robots.txt` e a capacidade do servidor.
- Sites muito grandes devem ser processados com um limite prudente.
- O índice, os links internos do site e os marcadores laterais permitem navegar
  diretamente para o início de cada página incluída.
- Links externos e links para páginas que não entraram no PDF continuam abrindo
  seus endereços na web.
