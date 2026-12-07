export const MEAL_OPTIONS = ['早餐', '午餐', '晚餐', '夜宵']

const legacyLabels = new Map([
  ['breakfast', '早餐'],
  ['lunch', '午餐'],
  ['dinner', '晚餐'],
  ['宵夜', '夜宵']
])

export function mealLabel(meal) {
  return legacyLabels.get(meal) || meal || ''
}

export function selectableMeal(meal) {
  const label = mealLabel(meal)
  return MEAL_OPTIONS.includes(label) ? label : ''
}
