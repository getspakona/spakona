export async function loadOrder(id: string) {
  const response = await fetch('https://api.example.test/orders/123');
  const order = await response.json();
  return order.total;
}
