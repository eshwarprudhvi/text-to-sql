-- Create application tables

CREATE TABLE customers (
    customer_id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(150) UNIQUE,
    city VARCHAR(100)
);

CREATE TABLE products (
    product_id SERIAL PRIMARY KEY,
    product_name VARCHAR(100) NOT NULL,
    price DECIMAL(10, 2) NOT NULL
);

CREATE TABLE orders (
    order_id SERIAL PRIMARY KEY,
    customer_id INT REFERENCES customers(customer_id),
    product_id INT REFERENCES products(product_id),
    quantity INT NOT NULL,
    order_date DATE NOT NULL
);

-- Insert customers
INSERT INTO customers (name, email, city) VALUES
('Rahul', 'rahul1@example.com', 'Hyderabad'),
('Rahul', 'rahul2@example.com', 'Chennai'),
('Priya', 'priya1@example.com', 'Bangalore'),
('Priya', 'priya2@example.com', 'Pune'),
('Arjun', 'arjun1@example.com', 'Chennai'),
('Sneha', 'sneha1@example.com', 'Hyderabad'),
('Kiran', 'kiran1@example.com', 'Mumbai'),
('Ananya', 'ananya@example.com', 'Delhi'),
('Vikram', 'vikram@example.com', 'Hyderabad');

-- Insert products
INSERT INTO products (product_name, price) VALUES
('Laptop', 65000),
('Laptop', 75000),
('Mobile', 25000),
('Headphones', 3000),
('Keyboard', 1500),
('Monitor', 12000);

-- Insert orders
INSERT INTO orders (customer_id, product_id, quantity, order_date) VALUES
(1, 1, 1, '2026-01-10'),
(2, 2, 2, '2026-01-11'),
(3, 3, 1, '2026-01-12'),
(4, 4, 3, '2026-01-13'),
(5, 5, 2, '2026-01-14'),
(6, 6, 1, '2026-01-15'),
(7, 1, 1, '2026-01-16');

-- Create read-only application user
CREATE ROLE sql_agent_user WITH LOGIN PASSWORD '12345678';

GRANT CONNECT ON DATABASE text_to_sql_db TO sql_agent_user;
GRANT USAGE ON SCHEMA public TO sql_agent_user;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO sql_agent_user;

ALTER DEFAULT PRIVILEGES IN SCHEMA public
GRANT SELECT ON TABLES TO sql_agent_user;
