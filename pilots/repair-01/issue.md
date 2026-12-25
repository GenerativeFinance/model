# Runway form reads "2,5" as 25

On the public runway form, a person who types a monthly growth rate as `2,5` gets a result for 25 percent. The form
gives no warning. The same happens with a space inside a number.

Expected:

- A rate that contains a comma gets an error on that field, and no result.
- A number with a space inside it gets the same.
- A dollar amount may use commas, but only to group digits in threes. `5,400,000` is accepted and `5,40,000` is not.
- Every value that is read correctly today keeps its meaning.

Fix it in the form's input adapter. Do not change the shared model code or an existing test.

Written for this pilot from the behaviour of the failing revision. It leaves out how the product fixed it.
