"""Tasks with one right number each, so the team and a single model can be scored the same way.

Each answer is worked out here in Python, not typed in by hand. The tasks mix the things
Swarm is meant to help with: several steps, traps that are easy to miss, and arithmetic.
"""

TASKS = [
    {"id": "gst-invoice",
     "q": "A shop sells 12 chairs at Rs 450 each and 8 stools at Rs 300 each. GST of 18% is "
          "added to the total. What is the final bill in rupees?",
     "answer": (12 * 450 + 8 * 300) * 1.18},
    {"id": "emi",
     "q": "A loan of Rs 5,00,000 is taken at 9% a year, compounded monthly, repaid in equal "
          "monthly instalments over 3 years. What is the monthly instalment, to the nearest rupee?",
     "answer": (lambda P, r, n: P * r * (1 + r) ** n / ((1 + r) ** n - 1))(500000, 0.09 / 12, 36)},
    {"id": "two-discounts",
     "q": "A Rs 120 item gets 15% off, then a further 10% off the reduced price. What does it "
          "cost now?",
     "answer": 120 * 0.85 * 0.9},
    {"id": "average-speed",
     "q": "A car drives 240 km to a city at 40 km/h and comes back the same way at 60 km/h. "
          "What is its average speed for the whole trip in km/h?",
     "answer": 2 * 240 / (240 / 40 + 240 / 60)},
    {"id": "up-down",
     "q": "A price rises by 10% and then falls by 10%. If it started at Rs 1,000, what is it now?",
     "answer": 1000 * 1.1 * 0.9},
    {"id": "survivors",
     "q": "Each round, 20% of the remaining players are knocked out. After 5 rounds, what "
          "percentage of the starting players have been knocked out? Give it to 2 decimal places.",
     "answer": 100 * (1 - 0.8 ** 5)},
    {"id": "server-bill",
     "q": "A server costs $0.15 an hour and runs 24 hours a day, 7 days a week. What does it "
          "cost for a 30-day month?",
     "answer": 0.15 * 24 * 30},
    {"id": "workers",
     "q": "6 people can paint a house in 10 days. How many days would 4 people take, working at "
          "the same rate?",
     "answer": 6 * 10 / 4},
    {"id": "fest-budget",
     "q": "A college fest has a budget of Rs 3,00,000. Stage and sound cost Rs 1,20,000, food is "
          "Rs 180 a head for 600 people, and 15% of the whole budget must be kept as a reserve. "
          "How much is left for everything else?",
     "answer": 300000 - 120000 - 180 * 600 - 0.15 * 300000},
    {"id": "cab-split",
     "q": "A cab charges Rs 50 to start plus Rs 18 per km. Four friends ride 23 km and split the "
          "fare equally, but one of them also pays a Rs 30 toll alone. How much does that person "
          "pay in total?",
     "answer": (50 + 18 * 23) / 4 + 30},
    {"id": "conversion",
     "q": "A website had 8,400 visitors in a month. 3.5% signed up, and 12% of those who signed "
          "up bought the Rs 499 plan. What was the month's revenue from the plan?",
     "answer": 8400 * 0.035 * 0.12 * 499},
    {"id": "train-meet",
     "q": "Two trains start 300 km apart and drive towards each other at 70 km/h and 80 km/h. "
          "How many minutes until they meet?",
     "answer": 300 / (70 + 80) * 60},
    {"id": "salary-hike",
     "q": "A salary of Rs 6,00,000 a year gets an 8% raise each year for 3 years. What is it "
          "after the third raise, to the nearest rupee?",
     "answer": 600000 * 1.08 ** 3},
    {"id": "tank",
     "q": "One pipe fills a tank in 6 hours and another empties it in 9 hours. If both are open "
          "and the tank starts empty, how many hours until it is full?",
     "answer": 1 / (1 / 6 - 1 / 9)},
    {"id": "break-even",
     "q": "A startup has fixed costs of Rs 2,40,000 a month. Each unit sells for Rs 1,200 and "
          "costs Rs 800 to make. How many units must it sell each month to break even?",
     "answer": 240000 / (1200 - 800)},
    {"id": "exam-weight",
     "q": "Final marks are 30% assignments, 20% mid-term and 50% final exam. A student scored "
          "82 on assignments and 64 on the mid-term. What score out of 100 do they need on the "
          "final to finish with exactly 75?",
     "answer": (75 - 0.3 * 82 - 0.2 * 64) / 0.5},
    {"id": "storage",
     "q": "A team stores 2.5 GB of logs a day and keeps 90 days of logs. Storage costs $0.023 "
          "per GB per month. What is the monthly storage bill once the 90 days are full?",
     "answer": 2.5 * 90 * 0.023},
    {"id": "markup-loss",
     "q": "A seller marks an item 40% above cost, then gives a 30% discount on the marked "
          "price. What is the profit or loss as a percentage of cost? Use a minus sign for a loss.",
     "answer": (1.4 * 0.7 - 1) * 100},
    {"id": "api-limit",
     "q": "An API allows 60 requests a minute. A job needs 10,000 requests and each request "
          "also waits 0.5 seconds before the next one can start on the same connection. Using "
          "one connection, how many minutes does the job take?",
     "answer": max(10000 / 60, 10000 * 0.5 / 60)},
    {"id": "mixture",
     "q": "20 litres of juice is 30% sugar syrup. How many litres of pure water must be added to "
          "make it 20% syrup?",
     "answer": 20 * 0.3 / 0.2 - 20},
]
