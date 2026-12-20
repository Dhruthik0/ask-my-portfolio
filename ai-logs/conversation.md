# AI-Assisted Development Record

## Ask My Portfolio --- Take-home Assessment A
------------------------------------------------------------------------

## How AI assistance was used

I led the project direction and used **Claude Code as an AI coding
assistant** as an helper in development. I used it to help inspect the
assessment and datasets, plan the architecture, implement parts of the
application, write and run tests, debug issues, compare model behaviour,
and conduct code reviews.

I remained responsible for selecting the assessment, setting
requirements, deciding how ambiguous financial rules should be handled,
choosing which recommendations to accept, reviewing the results, and
deciding what needed further work. I asked for explanations when I did
not understand a technical or financial concept and used those
explanations to make project decisions.

The implementation involved substantial AI assistance, particularly for
code generation, test creation, debugging, and review. This record does
not claim that all code was written manually.

The prompts below are standardized summaries of my prompts, grouped by
topic; they are not verbatim.

------------------------------------------------------------------------

# 2. Requirements, architecture, and implementation plan

### Prompt 1 --- Turn the assessment into an end-to-end technical plan

**Standardized prompt**

> Read the full assessment and dataset structure. Design an end-to-end
> architecture that satisfies every requirement: natural-language
> questions, SQL execution, visible working, a small web interface,
> independent expected answers, evaluation on two model configurations,
> and a concise README. Keep financial calculations outside the language
> model.

**AI response and outcome**

The proposed architecture used:

-   **DuckDB** for analytical queries over the supplied CSV data.
-   A tested data-preparation and SQL-view layer for financial
    calculations and data corrections.
-   An LLM layer to interpret the question and generate SQL against
    approved views.
-   A Python API to validate and execute the generated query.
-   A React interface to display the answer, explanation, SQL, and
    supporting rows.
-   A separate evaluation harness with independently calculated expected
    answers.

The design deliberately avoided asking the language model to perform
financial arithmetic. The model would interpret the question and propose
a query; deterministic code and SQL would calculate the result.

### Prompt 2 --- Plan the work in clear phases

**Standardized prompt**

> Break the implementation into small, testable tasks. Identify
> dependencies, tests, expected outputs, and the order in which the work
> should be completed. Keep the code understandable and make the project
> easy to explain during a live technical interview.

**AI response and outcome**

The work was divided into data preparation, financial calculations,
agent implementation, evaluation, API and frontend, and
documentation/submission. The plan included tests before implementation,
independent calculations for the evaluation answer key, and a
fresh-clone setup check.

### Prompt 3 --- Review the plan for edge cases before continuing

**Standardized prompt**

> Review the architecture and implementation plan against the brief and
> likely edge cases. Identify cases that could produce a confident but
> incorrect answer. Add tests and safeguards before treating the
> implementation as complete.

**AI response and outcome**

The review led to safeguards for dates outside the dataset range,
reversed date ranges, missing data, raw tables that could expose
uncorrected prices, invalid SQL, malformed model responses, provider
errors, and unsupported questions. The design also included explicit
refusal behaviour when the available data could not support an answer.

------------------------------------------------------------------------

# 3. Financial rules and data-quality decisions

### Prompt 4 --- Explain and implement portfolio valuation

**Standardized prompt**

> Explain how account holdings, cash balances, security prices, and
> foreign-exchange rates combine to calculate portfolio value in USD.
> Make the date handling explicit and ensure that missing or stale data
> cannot silently produce a misleading value.

**AI response and outcome**

The valuation logic was organized around positions, the relevant
security price, and the exchange rate for the relevant date. The
implementation used the latest available price on or before the
requested date where appropriate, while adding guards against dates
outside the dataset's coverage.

The review also identified that the assessment's wording could be read
differently for "market value" and "total value of all accounts." The
project therefore needed to distinguish securities value, cash, and
their combined total.

### Prompt 5 --- Correct the inconsistent GB1 price units

**Standardized prompt**

> Investigate why the GB1 holding appears materially overstated. Compare
> its quoted prices with the transaction data and determine whether the
> security is quoted in pence or pounds. Propose a correction that
> prevents the agent from querying the uncorrected values.

**AI response and outcome**

The data indicated that GB1 prices were quoted in pence while the
transaction amounts were in pounds. The cleaned price layer converts GB1
prices by dividing by 100. The raw price table is not exposed to the
agent, reducing the risk of accidentally using the uncorrected values.

### Prompt 6 --- Handle a fee with no available FX rate

**Standardized prompt**

> Decide how to handle a CHF-denominated fee when the supplied
> exchange-rate file contains no CHF rate. Do not invent a conversion
> rate. Explain how the fee should appear in account-level results and
> USD totals.

**AI response and outcome**

The CHF fee is retained and identified separately, but it is not
converted into USD or silently included in USD totals. Results that may
be affected should disclose the missing conversion rate.

### Prompt 7 --- Handle unsupported dates and ambiguous securities

**Standardized prompt**

> Define how the agent should respond when a question requests a date
> outside the supplied data range, or refers to a security category that
> matches more than one instrument. It should not guess or invent
> missing historical data.

**AI response and outcome**

The dataset's date coverage is used to determine whether a question can
be answered. The 2025 dividend-yield question is refused because the
supplied data begins in 2026. When "the bond fund" is ambiguous, the
response identifies both matching funds rather than choosing one without
explanation.

### Prompt 8 --- Explain realized and unrealized gains

**Standardized prompt**

> Explain realized and unrealized gains using examples from the
> portfolio. Implement realized gains using the average-cost method
> specified in the assessment, and distinguish sold units from units
> that remain held.

**AI response and outcome**

Realized gain is calculated for sold units as sale proceeds minus the
average-cost basis of those units. Unrealized gain represents the
difference between the current value and cost basis of units still held.
The average-cost method is used because the assessment explicitly
requires it.

### Prompt 9 --- Explain and validate Modified Dietz returns

**Standardized prompt**

> Explain the Modified Dietz return formula in beginner-friendly terms.
> Show how deposits and withdrawals are treated as external cash flows,
> how their timing weights are calculated, and why a simple end-value
> divided by start-value calculation can be misleading.

**AI response and outcome**

The formula was explained and checked with the assessment's late-deposit
example. External deposits and withdrawals are excluded from investment
profit and included in the denominator using their time weights. A
\$50,000 deposit made just before the period end produces a Modified
Dietz return of approximately 1.99% in the worked example, rather than
the misleading 52% from a naive value comparison.

### Prompt 10 --- Decide how to interpret market value and portfolio shares

**Standardized prompt**

> Compare the assessment's definition of market value with standard
> portfolio reporting practice. Identify which calculations depend on
> whether cash is included. Follow the brief where it defines market
> value, document the ambiguity, and show alternative figures where
> useful.

**AI response and outcome**

The assessment defines security market value as units multiplied by
price and FX rate, which excludes cash. The project therefore treats
securities-only value as the answer to market-value questions and
displays cash and the combined figure separately to make the distinction
visible.

For the equity-share question, the selected interpretation is
securities-only, with the cash-inclusive alternative shown alongside it.
The README records this as an assumption because the brief does not
explicitly define the denominator for portfolio shares.

**Decision:** Keep the answer key strict rather than accepting both
interpretations as equally correct. Preserve the alternative figure as
context, not as a way to inflate evaluation scores.

------------------------------------------------------------------------

# 4. Agent, API, frontend, and evaluation

### Prompt 11 --- Implement the question-to-SQL workflow

**Standardized prompt**

> Implement an agent that takes a plain-English portfolio question,
> generates SQL using the approved data views, validates the query,
> executes it with DuckDB, and returns a concise answer with its
> working. The language model must not calculate or invent financial
> figures. Add safe handling for invalid queries and unsupported
> questions.

**AI response and outcome**

Claude Code assisted with implementing the LLM client and agent
workflow, query validation, SQL execution, error handling, and answer
formatting. The intended flow is: user question → model-generated SQL →
validation → DuckDB execution → answer constructed from returned rows →
display of SQL and supporting data.

### Prompt 12 --- Build the API and React interface

**Standardized prompt**

> Add a lightweight Python API and a small React interface. Let the user
> submit a question and inspect the answer, explanation, SQL query, and
> rows used. Make loading, refusal, and provider-error states clear.

**AI response and outcome**

Claude Code assisted with the API and React implementation. The
interface was checked in a browser using controlled test responses.
Issues found during the visual review---such as numeric table alignment
and multi-row answer presentation---were corrected.

### Prompt 13 --- Build an independent evaluation harness

**Standardized prompt**

> Create at least 20 portfolio questions with expected answers
> calculated independently of the agent. Include the required assessment
> questions, variations, edge cases, and questions the data cannot
> answer. Run the same evaluation against two model configurations and
> report accuracy, latency, and estimated cost.

**AI response and outcome**

An independent pandas-based answer script was created separately from
the agent's SQL logic. The evaluation suite grew to 28 questions and
included supported, ambiguous, and unanswerable cases. Model runs were
recorded with provider limits and errors rather than silently dropping
incomplete requests.


------------------------------------------------------------------------

# 6. Recorded evaluation results and limitations

The conversation records the following results. These figures should be
checked against the final result files and README before submission,
especially if the prompt or code changed after a run.

  -----------------------------------------------------------------------
  Evaluation                          Recorded result
  ----------------------------------- -----------------------------------
  28-question evaluation, final run   Gemini 28/28; Groq 27/28 (r5 led
  (19 Dec, stamp 58cc8aa8fb95)        with the share including cash);
                                      OpenRouter 28/28

  Earlier held-out paraphrase check   139/150
  --- Gemini                          

  Earlier held-out paraphrase check   139/148 answered; 2 provider errors
  --- Groq `gpt-oss-20b`              

  Paraphrase check after prompt       Gemini 148/150 (16 Dec) and
  fixes (not held out)                149/150 on the final prompt
                                      (18 Dec); Groq `gpt-oss-120b`
                                      6/6 answered before its daily
                                      token limit
  -----------------------------------------------------------------------

The 28-question evaluation was developed with those questions in view,
so it should not be described as a fully held-out test. The earlier
held-out results are more informative about generalization. Later
prompt-tuned paraphrase results are useful evidence of improvement, but
they are not independent held-out results.

The free model tiers also imposed request and token limits. Runs
affected by those limits were recorded as partial rather than treated as
complete.

------------------------------------------------------------------------

# 7. Key decisions and ownership

The main decisions made during the project were:

1.  Select Take-home A because it aligns closely with the company's
    portfolio-querying product and has more directly testable financial
    rules.
2.  Use DuckDB and approved analytical views so financial calculations
    happen in SQL or deterministic code, not in the language model.
3.  Correct GB1's pence-denominated prices in a cleaned data layer and
    prevent the agent from querying the raw values.
4.  Keep the CHF fee visible but unconverted because the dataset has no
    CHF exchange rate.
5.  Refuse questions that require dates or information not present in
    the dataset.
6.  Use average cost for realized gains because the assessment specifies
    it.
7.  Exclude external deposits and withdrawals from investment profit and
    use Modified Dietz for period returns.
8.  Follow the brief's securities-only definition for market value,
    while displaying cash and combined value separately.
9.  Keep the equity-share evaluation strict and document the alternative
    cash-inclusive figure.
10. Keep evaluation scoring honest: do not change expected answers
    merely to make a model score higher, and distinguish prompt-tuned
    results from held-out results.

------------------------------------------------------------------------



## Closing disclosure

This project was developed through a combination of my direction,
technical decisions, hands-on review and AI-assisted implementation.
Claude Code was used as a coding assistant for
implementation, testing, debugging and review. I am responsible for
understanding the architecture, explaining the financial assumptions,
validating the results, and being able to make and justify changes to
the project.