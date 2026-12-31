# Grading in the app with your own key

RecallSpring can grade the answers you save in it (Review now, simulations, quizzes) right away, with an AI model you
pay for yourself. This also works on your phone, where no assistant can grade yet. Your assistants keep grading what
you answer in a conversation with them.

Set it up in **Settings › Assistants › Grading in the app**.

## What you need

One of these:

- **Azure OpenAI**: an Azure OpenAI resource with a deployed model. You need the endpoint
  (`https://<resource>.openai.azure.com`), the deployment name and a key.
- **Claude (Anthropic)**: an API key from the Claude Console (`console.anthropic.com` › API keys) and a model id,
  for example `claude-haiku-5-5` (the least expensive) or `claude-sonnet-5-5`.
- **Claude in Microsoft Foundry**: a Claude model deployed in a Foundry resource. You need the **Target URI**
  (`https://<resource>.services.ai.azure.com/anthropic`), the deployment name and the key.
- **OpenAI**: an API key from `platform.openai.com` › API keys and a model name, for example `gpt-5-mini`. No
  address: RecallSpring always uses `https://api.openai.com/v1`.
- **Another OpenAI-compatible service** (Gemini's OpenAI-compatible endpoint, OpenRouter, a model on your own
  computer, …): its base URL, a model name and a key. Only on a RecallSpring of your own: a shared (Cloud) server
  offers Claude, Claude in Foundry, Azure OpenAI and OpenAI. On such a server your key is stored encrypted, and like
  any hosted service that calls a provider for you, its operator could technically use it: set a budget at the
  provider as well.

A small, inexpensive model is enough for grading. RecallSpring shows what an answer costs once it has graded a few.

### Azure OpenAI, step by step

Azure's pages change from time to time; the names below are as of November 2026.

1. In the Azure portal, create an **Azure OpenAI** resource (or open the one you have).
2. Deploy a model (for example a "mini" model) and note the **deployment name** you give it.
3. Open the resource's **Keys and Endpoint** page and copy the **endpoint** and **Key 1**.
4. In **Cost Management**, set a **budget** for the subscription as well. RecallSpring has its own limit, but a budget
   at Azure protects you from everything else on the subscription too.

Azure credits pay for the models Microsoft sells itself (Azure OpenAI). Claude in Microsoft Foundry is billed through
the Azure Marketplace, where credits usually do not apply.

### Claude, step by step

- **With Anthropic's own key:** in the Claude Console, create an API key, add credit (or a payment method) and set a
  spend limit under Limits. In RecallSpring choose **Claude (Anthropic)** and enter the model and the key; there is no
  address to type.
- **In Microsoft Foundry:** in the Foundry portal, deploy a Claude model (Build › Models). Its **Details** tab shows
  the Target URI and the Key. Choose **Claude in Foundry** and enter both and the deployment name. Check the cost in
  Azure's **Cost Management**: Claude is billed through the Azure Marketplace.
- **Thinking:** newer Claude models think a little before they answer, and thinking is paid as output. RecallSpring
  asks for **Low** by default. Under **Edit** you can choose Medium or High for one model, for example the one for the
  harder questions: more careful feedback, more output tokens.

## Setting it up

1. Choose **Azure OpenAI**, **Claude (Anthropic)**, **Claude in Foundry**, **OpenAI** or **Other**
   (OpenAI-compatible; not on a shared server).
2. Enter the endpoint (or Target URI or base URL; none for Claude with Anthropic's key or for OpenAI), the deployment
   name (or model) and the key.
3. Set a **monthly limit** in USD ($5 to start). Grading stops at the limit; your answers stay saved and wait.
4. **Test and save** sends one tiny grading request. Only a key that works is stored.

The price per million tokens is filled in from the model's list price after the test. If the model is not in
RecallSpring's list, enter the price from your provider's price page (0 and 0 for a model on your own computer).

## What is sent, and where your key is kept

- With each answer: the question with its level and expected points, your answer and whether your notes were open, and
  the excerpts from your material the question is based on.
- The test when you add a key sends a made-up example, nothing of yours.
- Your key is stored encrypted on your RecallSpring server, outside the database and the backups. It is never shown
  again, not even to you: Settings shows only its last four characters. After restoring a backup on another server,
  add the key again.

## When answers are graded

You choose this when you add your first key, and can change it at any time.

- **Right away**: each answer you save in RecallSpring goes to your provider at once, and each one can cost you money.
  In Review now you go on to the next question; a dot with a dashed ring is being graded, and the grades are shown at
  the end.
- **When I ask** (chosen until you change it): answers wait; **Grade them with my key** grades them (with the expected price as a small note).
- **Leave them for my assistant**: as before setting it up.

Answers with photos, and answers you give in a conversation with an assistant, are always left to the assistant.

After **Grade them with my key**, the page shows how many are done, then a **Graded just now** card with each grade
and the first line of its feedback. **Results › Answers** lists your answers with the newest change first, so a
grade given today is at the top, marked **New** until you open it.

## Several models

You can add more models or deployments through the same endpoint and key, for example a small one for everyday
answers and a stronger one for the harder questions:

- **+ Add a model** tests the new model with one tiny request first.
- One model is the **default**. You can let another one grade the **harder questions** (Analyze, Evaluate).
- In an answer's details, **Grade again with …** grades it with another model. The earlier grade stays; the newest
  one counts.
- One monthly limit covers all models. Each has its own price.

## Several connections

You can keep several providers side by side, each with its own key and its own models, for example Azure OpenAI,
Claude in Microsoft Foundry and OpenRouter (up to 5 connections and 10 models in all):

- **+ Add a connection** opens the same setup form, without the limit: one monthly limit covers all connections.
  The key is tested first, and the first model of a new connection is not the default.
- The same provider twice is fine with a different address (two Azure resources). The same address again: add the
  model to the connection you already have.
- **Default model** and **Grade harder questions with** can be any model of any connection.
- When one connection stops working (key rejected, no credit, unknown model), only its card says so. Its answers
  wait; RecallSpring does not send them to another connection by itself. Use **Grade again with …**, which lists the
  models by connection, or choose another default.
- **Remove connection…** deletes its key and models; grades it gave stay. The connection with your default model can
  be removed once you choose a default from another connection.

## When it cannot grade

Your answer is always saved first, and it simply waits. RecallSpring never switches to another model or provider.

| You see | What to do |
|---|---|
| Monthly limit reached | Raise the limit in Settings, wait for the 1st, or grade with your assistant. |
| The provider did not accept your key | Change the key in Settings (a new key is tested first). |
| The provider does not know this model or deployment | Check the deployment name or model. |
| No credit left at the provider | Top up at the provider (for Claude: `console.anthropic.com`), then test again. |
| Claude declined to grade this answer | Rare. Grade it again, with another of your models, or leave it to your assistant. |
| The provider is busy / took too long | Grade again later. RecallSpring already tried twice more. |

Grades from the app are AI study feedback, not exam scores. As with an assistant's grade, a grade that cites
something your material does not contain is marked provisional.

## For the server owner

- `RS_SECRETS_KEY` (optional): an age identity (`AGE-SECRET-KEY-1…`) the keys are encrypted to. Without it,
  RecallSpring creates `secrets/server.agekey` once. On a server, setting it in `.env` keeps the key files useless
  without the server's environment.
- `RS_GRADING_ALLOW_PRIVATE_URLS=true` allows plain http and private addresses for "Other", for a model server on the
  same network. Off by default, so a learner cannot make the server call addresses inside its network.
- Details: `docs/04-AI-INTEGRATION.md` → Grading in the app; `docs/08-SECURITY-OPERATIONS.md` → Grading keys.
