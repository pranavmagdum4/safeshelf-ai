export default function Card({ tone, clickable, className = "", children, ...props }) {
  const classes = ["card"];
  if (tone) classes.push(`card--${tone}`);
  if (clickable) classes.push("card--clickable");
  if (className) classes.push(className);

  return (
    <div className={classes.join(" ")} {...props}>
      {children}
    </div>
  );
}
