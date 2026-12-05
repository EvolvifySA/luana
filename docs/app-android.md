# AtraVet na Play Store (app Android)

O AtraVet já é um **app instalável (PWA)**: manifesto, ícones, service worker e tela "sem conexão".
Para a Play Store, o site é empacotado como **TWA** (Trusted Web Activity) com o **Bubblewrap**, a
ferramenta oficial do Google. O app abre o sistema em tela cheia, sem barra de navegador, e toda
atualização feita no servidor já aparece no app — não precisa publicar versão nova a cada mudança.

## O que já está pronto no sistema

| Endereço | Para quê |
|---|---|
| `/manifest.webmanifest` | App da equipe (abre no login/painel) |
| `/manifest.webmanifest?app=portal` | App do tutor (abre no Portal do Tutor) |
| `/sw.js` | Service worker (tela sem internet, arquivos fixos em cache; **dados do paciente não ficam no aparelho**) |
| `/.well-known/assetlinks.json` | Prova de que o app é deste site (preencher `ANDROID_PACKAGE` e `ANDROID_SHA256` no `.env`) |
| `webapp/static/pwa/` | Ícones 192/512 (normal e *maskable*) e a tela "sem conexão" |

## Passo a passo (uma vez)

1. **Conta de desenvolvedor Google Play** — taxa única de US$ 25: https://play.google.com/console
2. **Instalar no computador:** Node.js 18+ e o Bubblewrap:
   ```
   npm i -g @bubblewrap/cli
   ```
3. **Gerar o projeto Android** (pasta vazia, fora do repositório):
   ```
   bubblewrap init --manifest https://SEU-DOMINIO/manifest.webmanifest
   ```
   - Pacote sugerido: `br.com.atrator.atravet` (app do tutor: `br.com.atrator.meupet` com `?app=portal`)
   - Ele cria a **chave de assinatura** (`android.keystore`). **Guarde a chave e a senha em lugar seguro**:
     sem elas não dá para publicar atualizações do app.
4. **Construir:**
   ```
   bubblewrap build
   ```
   Sai o `app-release-bundle.aab` (é este que vai para a Play Store).
5. **Pegar a digital SHA-256:**
   ```
   bubblewrap fingerprint list
   ```
   Depois de enviar à Play Store, use também a digital de **"Assinatura de apps do Google Play"**
   (Play Console → Configuração → Integridade do app).
6. **Colocar no servidor** (no `.env` da clínica/domínio do app) e reiniciar:
   ```
   ANDROID_PACKAGE=br.com.atrator.atravet
   ANDROID_SHA256=AA:BB:...:FF,11:22:...:99
   ```
   Conferir em `https://SEU-DOMINIO/.well-known/assetlinks.json`. Sem isso o app abre com a barra do navegador.
7. **Play Console:** criar o app, subir o `.aab`, preencher ficha da loja (ícone 512, capturas de tela,
   descrição), **Política de Privacidade** (usar `/privacidade` do site) e o questionário de
   **Segurança dos dados** (o app coleta dados de clientes/pets em nome da clínica; não vende dados).
8. Enviar para **teste interno** primeiro (até 100 testadores por e-mail), depois produção.

## Qual domínio o app abre?

Cada clínica tem o próprio endereço (ex.: `vet.evolvify.cloud`). Opções:
- **Um app por cliente grande** (o app abre direto no domínio dele), ou
- **Um app AtraVet único** que abre em um endereço central de login e manda cada usuário para a
  clínica dele (precisa de uma tela de escolha de clínica — fazer quando houver vários clientes).
Para o teste do anestesista volante, o app pode abrir direto no domínio dele.

## Custos
- Google Play: US$ 25 uma vez. Bubblewrap: grátis. Sem custo por usuário ou por download.
