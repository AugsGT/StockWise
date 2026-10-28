# Writing test questions: a brief for an evaluator

Thank you. This takes about 30 minutes and needs no programming.

## Please do not read first

To keep your questions independent, do not open the rest of this repository, ask how the
system works inside, or ask to see other test questions or expected answers.

## What the system is

An assistant inside a supermarket management application. A shop manager types a question.
The application records products, stock and expiry dates, sales, suppliers, purchase orders
and deliveries. It can look into why one product is running low and whether to order more.
It can also answer other questions about the shop, or say it cannot. It never approves or
sends an order by itself.

## The goal

To find out whether it understands what a manager means, looks up the right thing, names
figures correctly, asks back instead of guessing, and says when it does not know.

## Your task

Write 20 to 30 questions in your own words, as you would really type them. Casual wording,
short messages and mistakes are welcome. Include several of each:

1. Asking directly about one product running short
2. Hinting at it indirectly, or vaguely
3. About what demand is likely to be for a product
4. About whether a supplier or delivery is behind a problem
5. About stock going out of date
6. About other shop matters, **not** about one product running short
7. Ones a sensible assistant should ask you to clarify
8. About sales, profit, purchasing or other money matters
9. About things you think the shop may not keep any record of

Use these products: Fresh Milk, Greek Yogurt, Cheddar Cheese, White Bread, Butter
Croissant, Orange Juice, Sparkling Water. You may also mention products the shop does not
sell, or refer to a product loosely. Suppliers: Fresh Co, Dry Goods.

## What to send back

Fill in the first three columns of `template.csv`:

- `id`: your own numbering
- `question`: exactly as you would type it
- `expected_behaviour`: in your own words what a good assistant should do, for example
  "look into milk and check the supplier", "just list the items" or "ask which cheese"

Write your expectations before seeing any answer. Please also give your name or initials,
the date, and your connection to the author.
