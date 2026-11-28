export default function Button({ variant = "default", size, block, className = "", children, ...props }) {
  const classes = ["btn"];
  if (variant !== "default") classes.push(`btn--${variant}`);
  if (size) classes.push(`btn--${size}`);
  if (block) classes.push("btn--block");
  if (className) classes.push(className);

  return (
    <button className={classes.join(" ")} {...props}>
      {children}
    </button>
  );
}
